# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Estimate merits per hour for Powerplay transport, market flooding and combined return trips.

All three routes load in a system of the player's power, deliver or sell at the target and return to the origin.
A combined load fills the available Powerplay quota first and uses remaining cargo space for low-value market
goods from that origin.

Delivery values prefer consistent local payments for the active effect, followed by measurements for the same
effect and the configured rate. Exclude outliers that may include an assignment reward. Estimate the rank quota
from collections in a rolling window, excluding separate rank-up grants, before using the community rank table.
Use measured docking sequences for journey times and measured jump and stop durations for other routes. Flood
sales use the local payment law, observations under the same effect with the target's vulnerability applied,
then the configured law.

Confidence A uses locally measured payment and duration. B can use payments measured elsewhere for the same
effect. A configured payment, estimated journey or binding community quota gives confidence C. measure collects
evidence once during calibration. loop_lines evaluates individual systems.
"""

from __future__ import annotations

import heapq
import json
import math
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import lru_cache
from statistics import median
from typing import TYPE_CHECKING, Any

from emerit import i18n, market_selection, mining_loops, ranking_refresh, ship_role_reader, ship_roles, travel_estimates
from emerit import rank_prose as prose
from emerit.catalog import PAD_RANK
from emerit.catalog import ship_name as catalog_ship_name
from emerit.i18n import N_, Nn_
from emerit.msg import Ctx
from emerit.powerplay import canonical_power, iso_utc, parse_timestamp
from emerit.rules import GameRules, merits_before_advantage
from emerit.storage import db, repo

if TYPE_CHECKING:  # le module score importe celui-ci
    from emerit.score import Calibration

TRANSPORT = "transport_power_commodities"
FLOOD = "flood_markets"
# la ligne combinée n'est pas une activité du catalogue : elle compte quand ses deux parties sont cochées
COMBINED = "transport_flood_loop"
DELIVERY_KIND = "power_delivery"
# ce qui annule une boucle ici, d'après les règles : clé de `LoopLine.blocked` (en acquisition, aucun système d'appui à
# portée d'où partir ; le marché inondé hors d'un système en conflit)
OUT_OF_RANGE_BLOCK = "acquisition_range"
CONFLICT_BLOCK = "acquisition_conflict"
GRADES = ("A", "B", "C")


def _effect(effect: str | None) -> str:
    """Un effet Powerplay dans le détail d'une boucle (« déstabilisation », « Undermining »), « ? » sans effet."""
    return prose.term("effect", effect) if effect else "?"


def _num(value: float) -> str:
    """« 1 334 » : un nombre entier, espace pour les milliers."""
    return prose.legacy_decimal_replace(prose.native(value, ",.0f"), ",", " ")


def _dec(value: float, digits: int = 2) -> str:
    """« 6,83 » : décimale à la française."""
    return prose.legacy_decimal_replace(prose.native(value, f".{digits}f"), ".", ",")


def _minutes(seconds: float) -> str:
    """« 13 min », « 7,5 min » : la durée d'une boucle ou d'une escale."""
    minutes = seconds / 60.0
    return (
        prose.text(N_("{0} min"), prose.native(minutes, ".0f"))
        if minutes >= 10
        else prose.text(N_("{0} min"), prose.native(_dec(minutes, 1)))
    )


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def worst(grades: Iterable[str]) -> str:
    """La moins bonne lettre de confiance : C l'emporte sur B, B sur A."""
    return max(grades, key=GRADES.index, default="C")


# --- mesures : livraisons, reventes, boucles et collectes --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SystemLevel:
    """Ce qu'un système appliquait à un gain fait à un instant donné, en plus de ce que l'activité porte elle-même : son
    multiplicateur de pénalités (SSP, BFP ; 1 hors déstabilisation), s'il est connu (`known` : mesuré sur tes ventes et
    tes dons, ou relevé sans pénalité ; sinon indicatif, supposé ou non compté), et l'avantage d'escadron qui valait
    alors (fraction). Le score le donne pour chaque livraison et chaque revente, d'après la loi des ventes de minerai
    (`score.loop_levels`, D239) ; sans lui, aucune pénalité, l'avantage seul."""

    penalty: float = 1.0
    known: bool = True
    advantage: float = 0.0


# (système, état Powerplay au moment du gain, effet, instant) -> ce que le système appliquait alors
LevelOf = Callable[[int, str | None, str | None, str], SystemLevel]


def _plain_levels(conn: sqlite3.Connection, rules: GameRules) -> LevelOf:
    """Sans la loi des ventes : aucune pénalité, l'avantage d'escadron du moment dans le système (sa faction
    d'aujourd'hui)."""
    squadron = repo.squadron_state(conn)
    factions: dict[int, str | None] = {}

    def level(address: int, _state: str | None, _effect: str | None, at: str) -> SystemLevel:
        if address not in factions:
            found = conn.execute(
                "SELECT controlling_faction FROM systems WHERE system_address = ?", (address,)
            ).fetchone()
            factions[address] = found[0] if found is not None else None
        return SystemLevel(advantage=rules.merit_advantage(squadron, at or None, system_faction=factions[address]))

    return level


def _sources(items: Iterable[tuple[str, float, SystemLevel]]) -> tuple[tuple[str, float], ...]:
    """D'où vient une valeur mise en commun : (système, multiplicateur de pénalités retiré), dans l'ordre où ils
    viennent, le multiplicateur moyen d'un système pondéré par ce que pèse chacune de ses mesures."""
    found: dict[str, list[float]] = {}
    for name, weight, level in items:
        entry = found.setdefault(name, [0.0, 0.0])
        entry[0] += weight * level.penalty
        entry[1] += weight
    return tuple((name, round(total / weight, 3) if weight else 1.0) for name, (total, weight) in found.items())


def _pooled_text(systems: Sequence[tuple[str, float]], assumed: int, what: str, left: int = 0) -> str:
    """Describe the system-specific adjustments applied when pooling measurements, including unmeasured penalties
    and the samples omitted because their level is unknown.
    """
    lowered = [
        prose.text(N_("{0} ramenée de ×{1}"), prose.native(name, ""), prose.native(_dec(factor), ""))
        for name, factor in systems
        if abs(factor - 1.0) > 1e-9
    ]
    notes = list(lowered)
    if assumed:
        notes.append(_pooled_note(assumed, what, excluded=False))
    if left:
        notes.append(_pooled_note(left, what, excluded=True))
    return prose.add(
        prose.text(N_(", au niveau sans pénalité")),
        prose.text(N_(" ({0})"), prose.native(prose.join(prose.text(N_(" ; ")), notes), "")) if notes else "",
    )


def _pooled_note(count: Any, what: str, *, excluded: bool) -> Any:
    if prose.is_structured() and type(what) is str and what in ("livraison(s)", "revente(s)"):
        value = prose.native(count)
        if what == "livraison(s)":
            pair = (
                Nn_(
                    "{0} livraison(s) aux pénalités non mesurées laissée(s) de côté",
                    "{0} livraison(s) aux pénalités non mesurées laissée(s) de côté",
                )
                if excluded
                else Nn_(
                    "dont {0} livraison(s) aux pénalités non mesurées, indicatives ou supposées",
                    "dont {0} livraison(s) aux pénalités non mesurées, indicatives ou supposées",
                )
            )
        else:
            pair = (
                Nn_(
                    "{0} revente(s) aux pénalités non mesurées laissée(s) de côté",
                    "{0} revente(s) aux pénalités non mesurées laissée(s) de côté",
                )
                if excluded
                else Nn_(
                    "dont {0} revente(s) aux pénalités non mesurées, indicatives ou supposées",
                    "dont {0} revente(s) aux pénalités non mesurées, indicatives ou supposées",
                )
            )
        return prose.plural_text(pair, prose.count_ref(0), value)
    return (
        f"{count} {what} aux pénalités non mesurées laissée(s) de côté"
        if excluded
        else f"dont {count} {what} aux pénalités non mesurées, indicatives ou supposées"
    )


@dataclass(frozen=True, slots=True)
class DeliveryValue:
    """Ce que paie une unité livrée : mérites ÷ unités des livraisons qui s'accordent, leurs unités et leur nombre, et
    combien de livraisons ont été écartées (une prime d'assignation tombée au même instant). Mise en commun (par effet,
    ou neutre), elle est au niveau sans pénalité et hors avantage d'escadron (D239) : `systems` dit d'où elle vient,
    (système, multiplicateur de pénalités retiré), `assumed` combien de ses livraisons ont été ramenées de pénalités
    que tes mesures ne disent pas (quand aucune ne les dit), `left` combien ont été laissées de côté pour cela (quand
    d'autres les disent)."""

    per_unit: float
    units: int
    deliveries: int
    excluded: int = 0
    systems: tuple[tuple[str, float], ...] = ()
    assumed: int = 0
    left: int = 0


def agreeing(samples: Sequence[tuple[int, int]], tolerance: float) -> list[int]:
    """Indices des (unités, mérites) qui s'accordent sur un même taux à `tolerance` mérites près : le plus grand
    accord, et à égalité le taux le plus bas (une prime d'assignation ne fait qu'ajouter des mérites)."""
    bounds = [((merits - tolerance) / units, (merits + tolerance) / units) for units, merits in samples if units > 0]
    best: list[int] = []
    for probe in sorted(low for low, _high in bounds):
        inside = [index for index, (low, high) in enumerate(bounds) if low <= probe <= high]
        if len(inside) > len(best):
            best = inside
    return best


def _fold(samples: Sequence[tuple[int, int]], excluded: int = 0) -> DeliveryValue:
    units = sum(units for units, _merits in samples)
    merits = sum(merits for _units, merits in samples)
    return DeliveryValue(round(merits / units, 4), units, len(samples), excluded)


def _pool(entries: Sequence[tuple[int, float, str, SystemLevel]], excluded: int = 0) -> DeliveryValue:
    """Une unité livrée mise en commun : Σ mérites ramenés ÷ Σ unités, d'où elle vient et ce qui y est supposé. Les
    livraisons dont les pénalités sont connues passent seules quand il y en a : une livraison faite dans un système
    jamais relevé, ramenée du niveau supposé (×0,5), doublerait sinon une valeur que d'autres mesurent."""
    known = [entry for entry in entries if entry[3].known]
    chosen = known or list(entries)
    units = sum(entry[0] for entry in chosen)
    return DeliveryValue(
        round(sum(entry[1] for entry in chosen) / units, 4),
        units,
        len(chosen),
        excluded,
        _sources((name, float(count), level) for count, _base, name, level in chosen),
        sum(1 for entry in chosen if not entry[3].known),
        len(entries) - len(chosen),
    )


def delivery_values(
    conn: sqlite3.Connection, rules: GameRules, level_of: LevelOf | None = None
) -> tuple[dict[tuple[int, str], DeliveryValue], dict[str, DeliveryValue], DeliveryValue | None]:
    """Measure delivery rewards per unit for each system and effect. Normalize shared references for penalties and
    squadron advantages, and combine effects separately at a neutral target. Exclude rewards inconsistent with
    other deliveries at that system when an assignment may have contributed. A change of effect starts a
    separate payment comparison.
    """
    tolerance = rules.loops.rounding_merits
    level_of = level_of or _plain_levels(conn, rules)
    groups: dict[tuple[int, str], list[tuple[int, int, str, str | None, str]]] = {}
    for row in repo.power_deliveries(conn):
        key = (int(row["system_address"]), str(row["pp_activity"] or ""))
        name = str(row["star_system"] or key[0])
        entry = (int(row["items"]), int(row["merits"]), str(row["handed_at"] or ""), row["powerplay_state"], name)
        groups.setdefault(key, []).append(entry)
    by_system: dict[tuple[int, str], DeliveryValue] = {}
    pooled: dict[str, list[tuple[int, float, str, SystemLevel]]] = {}
    set_aside: dict[str, int] = {}
    for (address, effect), entries in groups.items():
        samples = [(units, merits) for units, merits, _at, _state, _name in entries]
        kept = agreeing(samples, tolerance)
        if not kept:
            continue
        by_system[(address, effect)] = _fold([samples[index] for index in kept], len(samples) - len(kept))
        if not effect:
            continue
        set_aside[effect] = set_aside.get(effect, 0) + len(samples) - len(kept)
        for index in kept:
            units, merits, at, state, name = entries[index]
            level = level_of(address, state, effect, at)
            base = float(merits_before_advantage(merits, level.advantage)) / level.penalty
            pooled.setdefault(effect, []).append((units, base, name, level))
    by_effect = {effect: _pool(entries, set_aside.get(effect, 0)) for effect, entries in pooled.items()}
    neutral = [
        (units, base / (1.0 + rules.bonus("*", effect)), name, level)
        for effect, entries in pooled.items()
        for units, base, name, level in entries
    ]
    return by_system, by_effect, _pool(neutral) if neutral else None


@dataclass(frozen=True, slots=True)
class FloodValue:
    """La loi du marché inondé recalée sur tes reventes : mérites par tonne à prix nul (`at_zero`, la loi étant
    at_zero × (1 − prix ÷ plafond)), sur combien de reventes et de tonnes, avantage d'escadron retiré (celui du joueur
    se rend à part, `Target.merit_bonus`). Regroupée par effet, elle est au niveau sans pénalité (chaque revente divisée
    par les pénalités de son système, D239) et, en déstabilisation, hors vulnérabilité (divisée par celle de la
    puissance qui tenait le système) ; `systems`, `assumed` et `left` comme pour une livraison (`DeliveryValue`)."""

    at_zero: float
    sales: int
    tons: int
    systems: tuple[tuple[str, float], ...] = ()
    assumed: int = 0
    left: int = 0


def flood_values(
    conn: sqlite3.Connection, rules: GameRules, level_of: LevelOf | None = None
) -> tuple[dict[tuple[int, str], FloodValue], dict[str, FloodValue]]:
    """Estimate flooding rewards at a normalized sale price, grouped by system and effect. Weight by eligible
    tonnage and price relative to the flooding ceiling. Remove the squadron advantage at the time of each sale,
    and normalize penalties and vulnerability before pooling systems.
    """
    ceiling = float(rules.verification.flood_price_max)
    level_of = level_of or _plain_levels(conn, rules)
    systems: dict[tuple[int, str], list[tuple[float, float, int, str, SystemLevel]]] = {}
    effects: dict[str, list[tuple[float, float, int, str, SystemLevel]]] = {}
    for row in repo.flood_sales(conn, int(ceiling)):
        tons = int(row["tons"])
        weight = tons * max(0.0, 1.0 - float(row["total_sale"]) / tons / ceiling)
        if weight <= 0:
            continue
        effect = str(row["pp_activity"] or "")
        address = int(row["system_address"])
        name = str(row["star_system"] or address)
        level = level_of(address, row["powerplay_state"], effect or None, str(row["sold_at"]))
        merits = float(merits_before_advantage(int(row["merits"]), level.advantage))
        systems.setdefault((address, effect), []).append((merits, weight, tons, name, level))
        if effect:
            base = merits / level.penalty
            # la vulnérabilité ne vaut qu'en sape (`GameRules.vulnerability`) : ailleurs, elle se rend à la cible
            if effect == "undermining":
                base /= rules.vulnerability(row["controlling_power"], FLOOD)
            effects.setdefault(effect, []).append((base, weight, tons, name, level))

    def fold(entries: list[tuple[float, float, int, str, SystemLevel]], pooled: bool) -> FloodValue:
        # mises en commun, les reventes dont les pénalités sont connues passent seules quand il y en a (`_pool`)
        chosen = ([e for e in entries if e[4].known] or entries) if pooled else entries
        merits, weight = sum(e[0] for e in chosen), sum(e[1] for e in chosen)
        value = FloodValue(round(merits / weight, 4), len(chosen), sum(e[2] for e in chosen))
        if not pooled:
            return value
        sources = _sources((e[3], e[1], e[4]) for e in chosen)
        assumed = sum(1 for e in chosen if not e[4].known)
        return replace(value, systems=sources, assumed=assumed, left=len(entries) - len(chosen))

    return (
        {key: fold(entries, False) for key, entries in systems.items()},
        {effect: fold(entries, True) for effect, entries in effects.items()},
    )


@dataclass(frozen=True, slots=True)
class MeasuredLoop:
    """Une boucle de tes journaux : amarrage de chargement au départ, amarrage de livraison ou de revente dans la
    cible, retour au départ ; `kinds` dit ce qui a été livré (« transport ») ou revendu (« flood »)."""

    origin: int
    origin_name: str
    target: int
    target_name: str
    seconds: float
    jumps: int
    at: str
    kinds: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MeasuredTrip:
    """A measured outbound journey without a return to the origin in the same session. Time runs from the last
    collection or purchase at the source to docking at the destination, excluding time spent waiting for the
    quota before loading.
    """

    origin: int
    origin_name: str
    target: int
    target_name: str
    seconds: float
    jumps: int
    at: str
    kinds: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QuotaWindow:
    """Unités prises dans une fenêtre glissante, au rang de sa première collecte ; `after_rank_up` : celles prises
    après une montée de rang tombée dans la fenêtre, qui rend un lot entier à part. Le quota de la fenêtre est ce qui
    reste (`quota`) : une montée de rang ne revient pas chaque demi-heure."""

    rank: int | None
    units: int
    at: str
    after_rank_up: int = 0

    @property
    def quota(self) -> int:
        return self.units - self.after_rank_up


@dataclass(frozen=True)
class LoopMeasures:
    """Ce que tes journaux disent des boucles de puissance, mesuré une fois par table."""

    loops: tuple[MeasuredLoop, ...] = ()
    # tes allers sans retour relevé (D240) : une route mesurée d'un seul côté
    trips: tuple[MeasuredTrip, ...] = ()
    # médiane entre deux sauts d'une même traversée, et combien d'écarts ; médiane d'une escale (approche, amarrage,
    # commerce, décollage, charge du premier saut), et sur combien de boucles
    jump_seconds: tuple[float, int] | None = None
    stop_seconds: tuple[float, int] | None = None
    # par vaisseau (clé du `Loadout`) : le plus long saut fait en charge, à l'aller de tes boucles (chargé au départ,
    # déchargé dans la cible). Le retour, à vide, saute plus loin et ne dit rien d'une soute pleine ; un vaisseau ne dit
    # rien d'un autre (D195 : le plus long saut de tous les vaisseaux et de toutes les charges servait d'estimation)
    jump_ranges: dict[str, float] = field(default_factory=dict)
    # le nom de chaque vaisseau tel que le client l'écrit au chargement du jeu (« Type-11 Prospector »)
    ship_names: dict[str, str] = field(default_factory=dict)
    # la meilleure fenêtre de collecte de chaque rang, et ton rang au dernier relevé
    windows: tuple[QuotaWindow, ...] = ()
    rank: int | None = None
    # par (système, effet) : un système qui change d'effet ne paie plus pareil ; par effet, ailleurs
    deliveries: dict[tuple[int, str], DeliveryValue] = field(default_factory=dict)
    delivery_by_effect: dict[str, DeliveryValue] = field(default_factory=dict)
    # la valeur d'une unité ramenée à une cible neutre (sans bonus d'effet ni avantage d'escadron), tous effets
    # confondus
    delivery_neutral: DeliveryValue | None = None
    flood: dict[tuple[int, str], FloodValue] = field(default_factory=dict)
    flood_by_effect: dict[str, FloodValue] = field(default_factory=dict)
    # tes boucles de minage (2 octobre 2026) : drones par tonne, trajets d'un appui à une cible, escales de vente,
    # détours aux drones (`emerit.mining_loops`)
    mining: mining_loops.MiningLoopMeasures = field(default_factory=mining_loops.MiningLoopMeasures)

    def route(self, origin: int, target: int) -> list[float]:
        """Durées de tes boucles mesurées de ce départ à cette cible, quoi qu'elles aient porté."""
        return [loop.seconds for loop in self.loops if loop.origin == origin and loop.target == target]

    def one_way(self, origin: int, target: int) -> list[MeasuredTrip]:
        """Tes allers sans retour relevé de ce départ à cette cible, quoi qu'ils aient porté (D240)."""
        return [trip for trip in self.trips if trip.origin == origin and trip.target == target]

    def jump_range_for(self, ship: str | None) -> tuple[float, str] | None:
        """Le saut en charge du vaisseau `ship` (clé du `Loadout`), mesuré à l'aller de tes boucles ; sans mesure pour
        lui, le plus court de tes autres vaisseaux mesurés, par prudence. (AL, clé du vaisseau mesuré), ou None."""
        if ship and ship in self.jump_ranges:
            return self.jump_ranges[ship], ship
        if not self.jump_ranges:
            return None
        key = min(self.jump_ranges, key=lambda k: (self.jump_ranges[k], k))
        return self.jump_ranges[key], key

    def ship_name(self, ship: str | None) -> str:
        """Le nom d'un vaisseau tel que le client l'écrit, sinon celui de la table des noms (`catalog.ship_name`),
        jamais la clé brute du journal (D195)."""
        return self.ship_names.get(ship or "") or catalog_ship_name(ship) or "?"


@dataclass(slots=True)
class _Stop:
    """Une escale : le premier amarrage dans un système, jusqu'au prochain saut ; ce qui y a été chargé ou déchargé."""

    system: int | None
    name: str
    at: datetime
    chain: int
    # les sauts qui y mènent : instant, longueur, vaisseau qui a sauté (clé du dernier `Loadout`)
    jumps: list[tuple[datetime, float | None, str | None]]
    loaded: set[str] = field(default_factory=set)
    unloaded: set[str] = field(default_factory=set)
    # la dernière collecte ou le dernier achat de l'escale : le départ d'un aller sans retour (D240)
    loaded_at: datetime | None = None


def _journey(
    conn: sqlite3.Connection, rules: GameRules
) -> tuple[list[_Stop], list[tuple[datetime, int, int | None]], list[datetime], int | None, dict[str, str]]:
    """Escales, collectes (instant, unités, rang), montées de rang, dernier rang et noms des vaisseaux, lus dans
    l'ordre des journaux. Un chargement du jeu, un arrêt ou une mort coupent la chaîne : une boucle ne les traverse
    pas. Chaque saut retient le vaisseau qui l'a fait (dernier `Loadout` ou chargement du jeu)."""
    names: dict[str, str] = {}
    ceiling = rules.verification.flood_price_max
    stops: list[_Stop] = []
    collects: list[tuple[datetime, int, int | None]] = []
    rank_ups: list[datetime] = []
    rank: int | None = None
    chain = 0
    jumps: list[tuple[datetime, float | None, str | None]] = []
    ship: str | None = None
    for row in repo.loop_events(conn):  # les champs utiles, lus par SQLite ; un Location n'y est qu'amarré
        event = str(row["event"])
        try:
            moment = parse_timestamp(str(row["timestamp"]))
        except (ValueError, TypeError):
            continue
        if event == "Loadout":
            ship = str(row["ship"] or "").lower() or ship
            continue
        if event == "LoadGame":
            ship = str(row["ship"] or "").lower() or ship
            local = row["ship_name"]
            if ship and isinstance(local, str) and local and not local.startswith("$"):
                names[ship] = local  # le nom du client (« Type-11 Prospector »)
            elif ship and ship not in names:
                # sinon la table des noms (« type8 » : « Type-8 Transporter »), jamais la clé brute du chargement
                names[ship] = catalog_ship_name(ship) or ship
        if event in ("LoadGame", "Shutdown", "Died"):
            chain += 1
            jumps = []
            continue
        if event == "FSDJump":
            jumps.append((moment, _float(row["jump_dist"]), ship))
            continue
        if event in ("Powerplay", "PowerplayRank"):
            value = _int(row["rank"])
            if value is not None:
                if rank is not None and value > rank:
                    rank_ups.append(moment)
                rank = value
            continue
        if event in ("Docked", "Location"):
            address = _int(row["address"])
            if address is None and row["system_address"] is not None:
                address = int(row["system_address"])
            name = str(row["name"] or row["star_system"] or address or "?")
            last = stops[-1] if stops else None
            if last is not None and last.chain == chain and last.system == address and not jumps:
                continue  # une autre station du même système, sans saut entre les deux : la même escale
            stops.append(_Stop(address, name, moment, chain, jumps))
            jumps = []
            continue
        stop = stops[-1] if stops and stops[-1].chain == chain else None
        count = _int(row["count"]) or 0
        if event == "PowerplayCollect":
            if count > 0:
                collects.append((moment, count, rank))
            if stop is not None:
                stop.loaded.add("transport")
                stop.loaded_at = moment
        elif event == "MarketBuy" and stop is not None:
            stop.loaded.add("flood")
            stop.loaded_at = moment
        elif event == "PowerplayDeliver" and stop is not None:
            stop.unloaded.add("transport")
        elif event == "MarketSell" and stop is not None:
            total = _int(row["total_sale"]) or 0
            if count > 0 and (_int(row["avg_paid"]) or 0) > 0 and total <= count * ceiling:
                stop.unloaded.add("flood")
    return stops, collects, rank_ups, rank, names


def _loops(
    stops: Sequence[_Stop], rules: GameRules
) -> tuple[list[MeasuredLoop], list[MeasuredTrip], list[float], dict[str, list[float]]]:
    """Boucles (chargement au départ, déchargement dans la cible, retour au départ), allers sans retour relevé (D240),
    écarts entre sauts d'une même traversée de ces boucles, et longueurs des sauts faits en charge, à l'aller des
    boucles et des allers, par vaisseau."""
    limit = rules.loops.loop_max_minutes * 60.0
    loops: list[MeasuredLoop] = []
    trips: list[MeasuredTrip] = []
    intervals: list[float] = []
    lengths: dict[str, list[float]] = {}
    for index, (first, middle) in enumerate(zip(stops, stops[1:], strict=False)):
        if first.chain != middle.chain or first.system is None or middle.system is None:
            continue
        if middle.system == first.system:
            continue
        kinds = first.loaded & middle.unloaded
        if not kinds:
            continue
        back = stops[index + 2] if index + 2 < len(stops) else None
        closed = back is not None and back.chain == first.chain and back.system == first.system
        if closed and back is not None:
            seconds = (back.at - first.at).total_seconds()
            if seconds <= 0 or seconds > limit:
                continue
            legs = (middle.jumps, back.jumps)
            loops.append(
                MeasuredLoop(
                    origin=first.system,
                    origin_name=first.name,
                    target=middle.system,
                    target_name=middle.name,
                    seconds=seconds,
                    jumps=sum(len(leg) for leg in legs),
                    at=iso_utc(first.at),
                    kinds=tuple(sorted(kinds)),
                )
            )
            for leg in legs:
                intervals.extend((b[0] - a[0]).total_seconds() for a, b in zip(leg, leg[1:], strict=False))
        else:
            # un aller sans retour : de la dernière collecte ou du dernier achat au départ à l'amarrage dans la cible
            seconds = (middle.at - (first.loaded_at or first.at)).total_seconds()
            if seconds <= 0 or 2.0 * seconds > limit:
                continue
            trips.append(
                MeasuredTrip(
                    origin=first.system,
                    origin_name=first.name,
                    target=middle.system,
                    target_name=middle.name,
                    seconds=seconds,
                    jumps=len(middle.jumps),
                    at=iso_utc(first.loaded_at or first.at),
                    kinds=tuple(sorted(kinds)),
                )
            )
        for _when, length, ship in middle.jumps:  # l'aller, en charge
            if length and ship:
                lengths.setdefault(ship, []).append(length)
    return loops, trips, intervals, lengths


def _windows(
    collects: Sequence[tuple[datetime, int, int | None]], rank_ups: Sequence[datetime], window: timedelta
) -> tuple[QuotaWindow, ...]:
    """La meilleure fenêtre glissante de chaque rang : ce que tu as pris dans les `window` qui suivent une collecte,
    sans le lot qu'une montée de rang tombée dans la fenêtre a rendu à part."""
    best: dict[int | None, QuotaWindow] = {}
    for index, (start, _count, rank) in enumerate(collects):
        end = start + window
        inside = [(when, count) for when, count, _rank in collects[index:] if when < end]
        units = sum(count for _when, count in inside)
        ups = [when for when in rank_ups if start < when < end]
        after = sum(count for when, count in inside if ups and when > ups[0])
        found = QuotaWindow(rank, units, iso_utc(start), after)
        current = best.get(rank)
        if current is None or found.quota > current.quota:
            best[rank] = found
    return tuple(sorted(best.values(), key=lambda w: (w.rank is None, w.rank or 0)))


_sheet_journeys: ContextVar[tuple[sqlite3.Connection, JourneyHistory] | None] = ContextVar(
    "sheet_journeys", default=None
)


class JourneyHistory:
    """Reuse one compact set of travel measurements across sheets of the same engine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entry: tuple[tuple, LoopMeasures] | None = None

    @contextmanager
    def using(self, conn: sqlite3.Connection) -> Iterator[None]:
        token = _sheet_journeys.set((conn, self))
        try:
            yield
        finally:
            _sheet_journeys.reset(token)

    def _read(self, conn: sqlite3.Connection, rules: GameRules) -> LoopMeasures:
        source = db.journal_snapshot_key(conn)
        if source is None:
            return _measure_journey(conn, rules)
        key = source, rules.verification.flood_price_max, rules.loops.loop_max_minutes, rules.loops.quota_window_minutes
        with self._lock:
            previous = self._entry
            if previous is not None and previous[0] == key:
                return previous[1]
        result = _measure_journey(conn, rules)
        # Keep only completed trip summaries. Long histories still produce the full result for this call.
        size = (
            len(result.loops)
            + len(result.trips)
            + len(result.windows)
            + len(result.jump_ranges)
            + len(result.ship_names)
        )
        if size <= 4096:
            characters = sum(
                len(route.origin_name) + len(route.target_name)
                for routes in (result.loops, result.trips)
                for route in routes
            )
            characters += sum(len(ship) + len(name) for ship, name in result.ship_names.items())
            characters += sum(map(len, result.jump_ranges))
            if characters <= 262_144:
                with self._lock:
                    if self._entry is previous:
                        self._entry = key, result
        return result


def _measure_journey(conn: sqlite3.Connection, rules: GameRules) -> LoopMeasures:
    stops, collects, rank_ups, rank, names = _journey(conn, rules)
    loops, trips, intervals, lengths = _loops(stops, rules)
    jump = (round(median(intervals), 1), len(intervals)) if intervals else None
    stop: tuple[float, int] | None = None
    if jump is not None and loops:
        stays = [max(0.0, (loop.seconds - loop.jumps * jump[0]) / 2.0) for loop in loops]
        stop = (round(median(stays), 1), len(stays))
    return LoopMeasures(
        loops=tuple(loops),
        trips=tuple(trips),
        jump_seconds=jump,
        stop_seconds=stop,
        jump_ranges={ship: max(found) for ship, found in lengths.items() if found},
        ship_names=names,
        windows=_windows(collects, rank_ups, timedelta(minutes=rules.loops.quota_window_minutes)),
        rank=rank,
    )


def measure(conn: sqlite3.Connection, rules: GameRules, level_of: LevelOf | None = None) -> LoopMeasures:
    """Tout ce que les boucles de puissance lisent dans tes journaux : livraisons, reventes, boucles, collectes.
    `level_of` dit ce que chaque système appliquait à un gain (pénalités, avantage d'escadron : `score.loop_levels`) ;
    sans lui, les valeurs mises en commun ne retirent que l'avantage d'escadron."""
    bound = _sheet_journeys.get()
    journey = bound[1]._read(conn, rules) if bound is not None and bound[0] is conn else _measure_journey(conn, rules)
    deliveries, by_effect, neutral = delivery_values(conn, rules, level_of)
    flood, flood_by_effect = flood_values(conn, rules, level_of)
    return replace(
        journey,
        jump_ranges=dict(journey.jump_ranges),
        ship_names=dict(journey.ship_names),
        deliveries=deliveries,
        delivery_by_effect=by_effect,
        delivery_neutral=neutral,
        flood=flood,
        flood_by_effect=flood_by_effect,
        mining=mining_loops.measure(conn, rules),
    )


def _summary_minutes(seconds: float, lang: i18n.Lang) -> str:
    return lang.tr("{0} min").format(lang.decimal(seconds / 60.0, 0 if seconds >= 600 else 1))


def trip_summaries(measures: LoopMeasures, *, lang: i18n.Lang | None = None) -> list[str]:
    """Describe the most frequently measured one-way routes that have no closed round-trip measurement. Identify an
    estimated return based on the outbound duration.
    """
    lang = lang or i18n.lang("fr")
    closed = {(loop.origin, loop.target) for loop in measures.loops}
    routes: dict[tuple[int, int], list[MeasuredTrip]] = {}
    for trip in measures.trips:
        if (trip.origin, trip.target) not in closed:
            routes.setdefault((trip.origin, trip.target), []).append(trip)
    out: list[str] = []
    for found in sorted(routes.values(), key=lambda trips: (-len(trips), median(tp.seconds for tp in trips))):
        first = found[0]
        one_way = float(median(tp.seconds for tp in found))
        jumps = float(median(tp.jumps for tp in found))
        count = lang.significant(jumps)
        times = (
            lang.tr("une fois") if len(found) == 1 else lang.tr("médiane de {0} allers").format(lang.num(len(found)))
        )
        out.append(
            lang.tr(
                "{0} → {1} : aller {2} ({4}). Sauts à l’aller : {3}. Boucle estimée : {5} si le retour dure autant."
            ).format(
                first.origin_name,
                first.target_name,
                _summary_minutes(one_way, lang),
                count,
                times,
                _summary_minutes(2.0 * one_way, lang),
            )
        )
    return out


def route_summaries(measures: LoopMeasures, *, lang: i18n.Lang | None = None) -> list[str]:
    """Summarize measured round-trip durations, sample counts and jumps, with the most frequently travelled routes
    first.
    """
    lang = lang or i18n.lang("fr")
    routes: dict[tuple[int, int], list[MeasuredLoop]] = {}
    for loop in measures.loops:
        routes.setdefault((loop.origin, loop.target), []).append(loop)
    out: list[str] = []
    for found in sorted(routes.values(), key=lambda loops: (-len(loops), median(lp.seconds for lp in loops))):
        first = found[0]
        jumps = float(median(lp.jumps for lp in found))
        out.append(
            lang.tr(
                "{0} ⇄ {1} : durée médiane {2}. Boucles mesurées : {3}. Nombre médian de sauts aller-retour : {4}."
            ).format(
                first.origin_name,
                first.target_name,
                _summary_minutes(median(lp.seconds for lp in found), lang),
                lang.num(len(found)),
                lang.significant(jumps),
            )
        )
    return out


# --- le modèle : trois lignes par système -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Place:
    """Un système : adresse, nom, position (None si inconnue) et état Powerplay."""

    address: int
    name: str
    position: tuple[float, float, float] | None = None
    state: str | None = None


@dataclass(frozen=True, slots=True)
class Offer:
    """Un prix de marché : la marchandise, le prix, la station qui le fait."""

    commodity: str
    price: int
    station: str
    market_id: int | None = None
    confirmed_at: str | None = None
    stock: int | None = None
    pad: str | None = None


@dataclass(frozen=True, slots=True)
class Target:
    """Inputs for estimating a destination, including the Powerplay effect, controller, focused bonus, delivery
    access, conflicts and the squadron merit advantage. Undermining uses the same penalty factors as mining.
    penalty_known identifies a measured adjustment or an observation of no penalty. penalty_detail records the
    evidence for the adjustment.
    """

    place: Place
    effect: str | None
    power: str | None = None
    bonus: float = 0.0
    station: bool = True
    in_conflict: bool = False
    merit_bonus: float = 0.0
    penalty: float | None = 1.0
    penalty_known: bool = True
    penalty_detail: str = ""

    def penalty_text(self) -> tuple[float, str, bool]:
        """Ce que ses pénalités font à une valeur venue d'ailleurs : (multiplicateur, « ; × 0,78 ici (rendement mesuré
        dans ce système : 2 vente(s) appariée(s) ici) », connues ?), rien hors déstabilisation."""
        if not self.penalty_detail:
            return 1.0, "", True
        if self.penalty is None:
            return (
                1.0,
                prose.text(N_(" ; pénalités de ce système non comptées ({0})"), prose.native(self.penalty_detail, "")),
                False,
            )
        return (
            self.penalty,
            prose.text(
                N_(" ; × {0} ici ({1})"), prose.native(_dec(self.penalty), ""), prose.native(self.penalty_detail, "")
            ),
            self.penalty_known,
        )


@dataclass(frozen=True, slots=True)
class LoopLine:
    """Une ligne du tableau des activités : clé, libellé, mérites par heure, confiance, d'où vient le chiffre ; `parts`
    nomme les activités qu'une ligne combinée réunit ; `blocked`, ce qui l'annule ici d'après les règles (lisible,
    jamais retenue, comme `candidates.ActivityScore.blocked`)."""

    key: str
    label: str
    merits_per_hour: float | None
    confidence: str | None
    detail: str
    parts: tuple[str, ...] = ()
    blocked: str | None = None
    # Any community factor keeps the existing rules-based explanation, even when other factors are measured.
    source: str | None = None
    market_selections: tuple[dict[str, Any], ...] = ()
    plan: dict[str, Any] | None = None
    unavailable: str | None = None


def in_conflict(value: Any, rules: GameRules, power: str | None = None) -> bool:
    """Un système inoccupé est-il en conflit d'acquisition ? Au moins `conflict_min_powers` puissances au seuil de
    conflit (`[powerplay.control] conflict_threshold`), dont la tienne quand `power` est donnée, la progression des
    journaux se lisant en fraction du seuil d'acquisition. La refcard d'Ian Doncaster (lue le 2 octobre 2026) : « a
    neutral system in which two or more Powers (including yours) have reached the Conflict threshold » ; jusque-là, une
    seule puissance au seuil suffisait à Emerit (D195)."""
    entries = value
    if isinstance(value, str):
        try:
            entries = json.loads(value)
        except ValueError:
            return False
    if not isinstance(entries, list):
        return False
    threshold = rules.control.conflict_threshold / rules.control.acquisition_threshold
    reached = {
        str(canonical_power(str(entry.get("Power") or "")) or "")
        for entry in entries
        if isinstance(entry, Mapping)
        and isinstance(entry.get("ConflictProgress"), int | float)
        and float(entry["ConflictProgress"]) >= threshold
    }
    if len(reached) < rules.control.conflict_min_powers:
        return False
    return not power or str(canonical_power(power) or power) in reached


# pourquoi tel vaisseau fait les boucles (`repo.Fleet.transport_rule`)
SHIP_RULE_WORDS = {
    "delivery": N_("le vaisseau de ta dernière livraison Powerplay"),
    "current": N_("ton vaisseau actuel"),
    "hold": N_("ton dernier vaisseau doté d'une soute"),
}


def has_station(stations: Iterable[Mapping[str, Any]], required_pad: str, closed: frozenset[str]) -> bool:
    """Une station où livrer : ni porte-vaisseaux, ni fermée, avec un pad à la taille du vaisseau."""
    need = PAD_RANK.get(required_pad, 0)
    return any(
        not station.get("is_carrier")
        and not station.get("is_stronghold_carrier")
        and station.get("status") not in closed
        and PAD_RANK.get(str(station.get("max_pad") or ""), -1) >= need
        for station in stations
    )


class LoopContext:
    """Ce qu'il faut pour chiffrer les boucles d'un système : tes systèmes, leurs marchés, ta soute, les réglages.
    Construit une fois par table ; les prix d'un système ne se lisent qu'une fois pour toutes les cibles."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        power: str,
        own: Sequence[Place],
        capacity: int | None,
        required_pad: str,
        max_age_hours: float,
        now: datetime,
        closed: frozenset[str] = frozenset(),
        ship: repo.Ship | None = None,
        ship_rule: str = "",
        selection: market_selection.Snapshot | None = None,
        role_context: ship_roles.RoleEvaluationContext | None = None,
    ) -> None:
        self.conn = conn
        self.power = power
        self.own = tuple(own)
        self.by_address = {place.address: place for place in self.own}
        self.capacity = capacity
        # le vaisseau des boucles et pourquoi lui (`repo.Fleet.transport`) : sa soute, son saut en charge
        self.ship = ship
        self.ship_rule = ship_rule
        self.required_pad = required_pad
        self.max_age_hours = max_age_hours
        self.now = now
        self.closed = closed
        self.role_context = role_context
        self.selection = (
            selection
            if selection is not None
            else market_selection.load(conn)
            if conn is not None
            else market_selection.Snapshot({})
        )
        # These readers belong to one ranking snapshot and are shared by its hulls.
        # Keep only recent target pages. Supplies and pad evidence recur across nearby destinations.
        self._station_rows = lru_cache(maxsize=128)(lambda address: repo.station_offers(conn, address))
        self._offers_by_pad = lru_cache(maxsize=256)(self._read_offers)
        self._quotes_by_pad = lru_cache(maxsize=32)(self._read_quotes)
        self._supplies_by_pad = lru_cache(maxsize=2048)(self._read_supplies)
        self._supply_territory = lru_cache(maxsize=8)(
            lambda states: json.dumps([place.address for place in self.own if place.state in states])
        )
        self._possible_suppliers = lru_cache(maxsize=128)(self._read_possible_suppliers)
        self._origin_pads = lru_cache(maxsize=None)(self._read_origin_pad)
        self._last_origins: dict[str, tuple[Any, list]] = {}
        self._selection_facts: dict[int, dict[str, Any]] = {}
        self._contexts: dict[str, LoopContext] = {}
        self._admission: tuple[LoopMeasures, str | None] | None = None
        # ce que l'évaluation lit une fois par table sur tes systèmes (les appuis d'une acquisition : leurs anneaux,
        # tes sessions), par clé de l'appelant
        self.memo: dict[Any, Any] = {}

    def for_role(self, context: ship_roles.RoleEvaluationContext) -> LoopContext:
        """Reuse received places and quotes while keeping each role's admission."""
        if context.fingerprint in self._contexts:
            return self._contexts[context.fingerprint]
        role = context.role
        capacity = ship_role_reader.effective_capacity(context)
        model, tools = role.field("model").value, role.field("tools").value
        ship = (
            repo.Ship(
                model,
                role.ship_key[2] if role.ship_key is not None else None,
                catalog_ship_name(model) or model,
                capacity,
                tools or "",
                role.field("model").at or "",
            )
            if model is not None
            else None
        )
        found = copy(self)
        found.capacity = capacity
        found.required_pad = role.field("pad").value
        found.ship = ship
        found.ship_rule = ""
        found.role_context = context
        found._admission = None
        self._contexts[context.fingerprint] = found
        return found

    def role_problem(self, measures: LoopMeasures) -> str | None:
        if self._admission is None or self._admission[0] is not measures:
            self._admission = measures, _role_problem(self.role_context, measures, self.capacity)
        return self._admission[1]

    def same_configuration(self, other: LoopContext) -> bool:
        if self is other:
            return True
        if self.role_context is None or other.role_context is None:
            return False
        left, right = self.role_context.role, other.role_context.role
        if left.legacy and right.legacy:
            return left.fields == right.fields
        if (
            left.ship_key != right.ship_key
            or left.ship_key is None
            or left.reference is None
            or right.reference is None
        ):
            return False
        if left.reference.source_key != right.reference.source_key:
            return False
        if self.role_context.physical_cargo_outfit and other.role_context.physical_cargo_outfit:
            # A cargo role can carry unrelated mining declarations. Compare the physical
            # outfit and the actual load, pad and travel inputs used by this rotation.
            return (
                self.capacity == other.capacity
                and self.required_pad == other.required_pad
                and _observed_cargo_route(self.role_context) == _observed_cargo_route(other.role_context)
                and all(
                    left.field(key).value == right.field(key).value
                    for key in (
                        "model",
                        "capacity",
                        "empty_range",
                        "loaded_range",
                        "reference_load",
                        "maximum_jump_range",
                    )
                )
            )
        return left.fields == right.fields

    def route(self, origin: Place, distance: float | None, target: Target, measures: LoopMeasures) -> _Route | None:
        if self.role_problem(measures) is not None:
            return None
        if self.role_context is not None and not self.role_context.role.legacy:
            if _observed_cargo_route(self.role_context):
                role = self.role_context.role
                return _estimated_route(
                    origin,
                    distance,
                    target,
                    measures,
                    role.field("model").value,
                    maximum_range=role.field("maximum_jump_range").value,
                )
            return _declared_route(origin, distance, target, measures, self.role_context, self.capacity)
        ship = self.ship.key if self.ship is not None else None
        return _measured_route(origin, target, measures) or _estimated_route(origin, distance, target, measures, ship)

    @classmethod
    def load(
        cls,
        conn: sqlite3.Connection,
        *,
        power: str,
        required_pad: str,
        max_age_hours: float,
        now: datetime,
        closed: frozenset[str] = frozenset(),
        ships: repo.Fleet | None = None,
        selection: market_selection.Snapshot | None = None,
    ) -> LoopContext:
        """Le contexte d'une table ; `ships` : tes vaisseaux (`repo.fleet`), lus ici à défaut. Les boucles se chiffrent
        avec le vaisseau du transport (`repo.Fleet.transport`), plus avec le vaisseau courant."""
        own = [Place(a, n, (x, y, z), s) for a, n, x, y, z, s in repo.power_systems(conn, power)]
        fleet = ships if ships is not None else repo.fleet(conn)
        ship = fleet.transport
        return cls(
            conn,
            power=power,
            own=own,
            capacity=ship.capacity if ship is not None else repo.cargo_capacity(conn),
            required_pad=required_pad,
            max_age_hours=max_age_hours,
            now=now,
            closed=closed,
            ship=ship,
            ship_rule=fleet.transport_rule,
            selection=selection,
        )

    def hold_text(self) -> str:
        """« soute de 342 t (Type-8 Transporter, le vaisseau de ta dernière livraison Powerplay) »."""
        text = prose.text(N_("soute de {0} t"), prose.native(_num(self.capacity), ""))
        if self.ship is None:
            return text
        why = SHIP_RULE_WORDS.get(self.ship_rule)
        return (
            prose.text(
                N_("{0} ({1}, {2})"), prose.native(text), prose.native(self.ship.name), prose.native(prose.text(why))
            )
            if why
            else prose.text(N_("{0} ({1})"), prose.native(text), prose.native(self.ship.name))
        )

    def _read_origin_pad(self, address: int) -> tuple[str | None, bool]:
        """Largest documented fixed pad and whether another open pad could be usable."""
        if self.conn is None:
            return None, True
        best, uncertain, seen = None, False, False
        for size, carrier, stronghold, status in self.conn.execute(
            "SELECT COALESCE(max_pad, CASE WHEN json_valid(landing_pads) THEN CASE"
            " WHEN json_extract(landing_pads, '$.Large') > 0 THEN 'L'"
            " WHEN json_extract(landing_pads, '$.Medium') > 0 THEN 'M'"
            " WHEN json_extract(landing_pads, '$.Small') > 0 THEN 'S' END END),"
            " is_carrier, is_stronghold_carrier, status FROM stations WHERE system_address=?",
            (address,),
        ):
            seen = True
            if carrier or stronghold or status in self.closed:
                continue
            if size in PAD_RANK:
                if best is None or PAD_RANK[size] > PAD_RANK[best]:
                    best = size
            else:
                uncertain = True
        return best, uncertain or not seen

    def _read_offers(self, address: int, need: int) -> tuple[list[sqlite3.Row], list[sqlite3.Row], float]:
        admitted, removed = [], []
        expires = math.inf
        if need > PAD_RANK["L"]:
            return admitted, removed, expires
        excluded = self.selection.excluded(address)
        for row in self._station_rows(address):
            if row["is_carrier"] or row["is_stronghold_carrier"] or row["status"] in self.closed:
                continue
            if PAD_RANK.get(str(row["max_pad"] or ""), -1) < need:
                continue
            stamp = row["last_confirmed_at"] or row["observed_at"]
            try:
                observed = parse_timestamp(str(stamp))
                age = (self.now - observed).total_seconds() / 3600.0
            except (ValueError, TypeError):
                continue
            if age <= self.max_age_hours:
                expires = min(expires, observed.timestamp() + self.max_age_hours * 3600)
                (removed if row["market_id"] in excluded else admitted).append(row)
        return admitted, removed, expires

    def _pad_rank(self) -> int:
        return PAD_RANK.get(self.required_pad, PAD_RANK["L"] + 1 if self.role_context is not None else 0)

    def origins_for(self, target: Target, rules: GameRules, measures: LoopMeasures | None = None) -> list:
        """Reuse candidate origins across this destination's hulls, keeping only one destination per activity."""
        kind = "flood" if measures is not None else "transport"
        key = (target.place, target.effect, rules, measures)
        saved = self._last_origins.get(kind)
        if saved is None or saved[0] != key:
            origins = (
                _flood_origins(target, self, rules, measures) if measures is not None else _origins(target, self, rules)
            )
            self._last_origins[kind] = (key, origins)
        else:
            origins = saved[1]
        if (validity := ranking_refresh.observing.get()) is not None:
            validity.include_origins(origins, 0 if measures is not None else 1)
        return origins

    def _offers(self, address: int) -> list[sqlite3.Row]:
        offers, _, expires = self._offers_by_pad(address, self._pad_rank())
        self._observe_offers(expires)
        return offers

    @staticmethod
    def _observe_offers(expires: float) -> None:
        # A cached purchase or sale can be used by several destinations and ships.
        if (validity := ranking_refresh.observing.get()) is not None:
            validity.until = min(validity.until, expires)

    def _read_possible_suppliers(self, states: tuple[str, ...], commodity: str) -> frozenset[int]:
        """An indexed necessary condition shared by all destinations of this effect and every hull."""
        rows = self.conn.execute(
            "SELECT DISTINCT s.system_address FROM json_each(?) a"
            " CROSS JOIN stations s ON s.system_address=a.value"
            " WHERE EXISTS (SELECT 1 FROM market_observations o WHERE o.market_id=s.market_id"
            " AND o.commodity=? AND o.is_latest=1 AND o.buy_price>0 AND (o.supply IS NULL OR o.supply>0))",
            (self._supply_territory(states), commodity),
        )
        return frozenset(address for (address,) in rows)

    def market_selections(self, places: Iterable[tuple[str, Place]]) -> tuple[dict[str, Any], ...]:
        """Local provenance names only scoped market choices for the supplied roles and places."""
        if self.conn is None:
            return ()
        found = []
        seen: set[tuple[str, int]] = set()
        for role, place in places:
            key = role, place.address
            if key in seen or not self.selection.excluded(place.address):
                continue
            seen.add(key)
            facts = self._selection_facts.get(place.address)
            if facts is None:
                facts = self.selection.facts(self.conn, place.address)
                self._selection_facts[place.address] = facts
            found.append({**facts, "role": role, "system_name": place.name})
        return tuple(found)

    def quotes(self, address: int, ceiling: int) -> list[Offer]:
        """Ce que les stations du système paient, à `ceiling` cr/t au plus : la moins chère d'abord, la mieux payée
        en mérites (une par marchandise, à la station qui la paie le moins)."""
        offers, expires = self._quotes_by_pad(address, self._pad_rank(), ceiling)
        self._observe_offers(expires)
        return list(offers)

    def _read_quotes(self, address: int, need: int, ceiling: int) -> tuple[list[Offer], float]:
        best: dict[str, Offer] = {}
        offers, _, expires = self._offers_by_pad(address, need)
        for row in offers:
            price = int(row["sell_price"] or 0)
            commodity = str(row["commodity"])
            if 0 < price <= ceiling and (commodity not in best or price < best[commodity].price):
                best[commodity] = Offer(
                    commodity,
                    price,
                    str(row["station_name"] or "?"),
                    row["market_id"],
                    row["last_confirmed_at"] or row["observed_at"],
                    pad=row["max_pad"],
                )
        return sorted(best.values(), key=lambda offer: (offer.price, offer.commodity)), expires

    def supplies(self, address: int) -> dict[str, Offer]:
        """Ce que les stations du système vendent (offre > 0), au prix d'achat le plus bas."""
        return {key: offers[0] for key, offers in self._supplies(address, excluded=False).items()}

    def excluded_supplies(self, address: int) -> dict[str, Offer]:
        """Fresh physical supply offers removed by this captured choice, for local provenance only."""
        return {key: offers[0] for key, offers in self._supplies(address, excluded=True).items()}

    def _supplies(self, address: int, *, excluded: bool) -> dict[str, list[Offer]]:
        result, expires = self._supplies_by_pad(address, self._pad_rank(), excluded)
        self._observe_offers(expires)
        return result

    def _read_supplies(self, address: int, need: int, excluded: bool) -> tuple[dict[str, list[Offer]], float]:
        sellers: dict[str, list[Offer]] = {}
        admitted, removed, expires = self._offers_by_pad(address, need)
        for row in removed if excluded else admitted:
            price, supply = int(row["buy_price"] or 0), row["supply"]
            commodity = str(row["commodity"])
            if price > 0 and (supply is None or supply > 0):
                sellers.setdefault(commodity, []).append(
                    Offer(
                        commodity,
                        price,
                        str(row["station_name"] or "?"),
                        row["market_id"],
                        row["last_confirmed_at"] or row["observed_at"],
                        supply,
                        row["max_pad"],
                    )
                )
        for key, offers in sellers.items():
            # At any load a dearer seller with no more stock cannot win. An
            # unquantified offer can beat a small lot but cannot corroborate it.
            useful = []
            high_stock = 0
            unknown = False
            for offer in sorted(offers, key=lambda offer: offer.price):
                if offer.stock is None:
                    if unknown:
                        continue
                    unknown = True
                elif offer.stock > high_stock:
                    high_stock = offer.stock
                else:
                    continue
                useful.append(offer)
            sellers[key] = useful
        return sellers, expires


@dataclass(frozen=True, slots=True)
class LoopFactor:
    """Un facteur chiffré : sa valeur, sa lettre de confiance, et la phrase qui dit d'où il vient."""

    value: float
    grade: str
    text: str
    from_rules: bool = False


@dataclass(frozen=True, slots=True)
class _Route:
    origin: Place
    seconds: float
    grade: str
    text: str


def _distance(a: Place, b: Place) -> float | None:
    if a.position is None or b.position is None:
        return None
    return math.dist(a.position, b.position)


def _origins(target: Target, ctx: LoopContext, rules: GameRules) -> list[tuple[float | None, Place]]:
    """Les systèmes d'où partent les marchandises pour cet effet (`[powerplay.loops.transport.origins]`), le plus
    proche de la cible d'abord : un Défendu en déstabilisation, un Défendu autre que la cible en renforcement, un
    Consolidé ou un Défendu d'appui à portée en acquisition."""
    loops = rules.loops
    states = loops.origins.get(target.effect or "", ())
    capital = None if loops.from_headquarters else rules.headquarters.get(str(canonical_power(ctx.power) or ctx.power))
    reach = rules.mining_rules.acquisition_range_ly if target.effect == "acquisition" else None
    out: list[tuple[float | None, Place]] = []
    for place in ctx.own:
        if place.state not in states or place.address == target.place.address:
            continue
        if capital and place.name.lower() == capital.lower():
            continue
        distance = _distance(place, target.place)
        if reach is not None and (distance is None or distance > float(reach.get(str(place.state), -1.0))):
            continue
        out.append((distance, place))
    out.sort(key=lambda item: (item[0] is None, item[0] or 0.0, item[1].name))
    return out


def _measured_route(origin: Place, target: Target, measures: LoopMeasures) -> _Route | None:
    """La boucle de tes journaux de ce départ à cette cible : la médiane de tes boucles fermées (A), sinon deux fois
    celle de tes allers sans retour relevé, le retour supposé égal à l'aller (B, D240)."""
    seconds = measures.route(origin.address, target.place.address)
    if seconds:
        value = float(median(seconds))
        return _Route(
            origin,
            value,
            "A",
            prose.plural_text(
                Nn_(
                    (
                        "boucle {0} ⇄ {1} : {2}, médiane de tes {3} boucle(s) mesurée(s) (amarrage au départ, "
                        "livraison ou revente, retour)"
                    ),
                    (
                        "boucle {0} ⇄ {1} : {2}, médiane de tes {3} boucle(s) mesurée(s) (amarrage au départ, "
                        "livraison ou revente, retour)"
                    ),
                ),
                prose.count_ref(3),
                prose.native(origin.name, ""),
                prose.native(target.place.name, ""),
                prose.native(_minutes(value), ""),
                prose.native(len(seconds), ""),
            ),
        )
    trips = measures.one_way(origin.address, target.place.address)
    if not trips:
        return None
    one_way = float(median(trip.seconds for trip in trips))
    jumps = float(median(trip.jumps for trip in trips))
    count = prose.native(jumps, ".0f") if jumps.is_integer() else _dec(jumps, 1)
    return _Route(
        origin,
        2.0 * one_way,
        "B",
        prose.counted_text(
            (
                lambda _args: (
                    Ctx(
                        "ranking.e3-319.count.pp",
                        (
                            "boucle {0} ⇄ {1} ≈ {2} : l'aller mesuré {3} ({4} saut(s), médiane de tes {5} "
                            "aller(s) sans retour relevé, de ta dernière collecte ou ton dernier achat à "
                            "l'amarrage dans la cible), le retour supposé égal"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-319.count.sp",
                        (
                            "boucle {0} ⇄ {1} ≈ {2} : l'aller mesuré {3} ({4} saut(s), médiane de tes {5} "
                            "aller(s) sans retour relevé, de ta dernière collecte ou ton dernier achat à "
                            "l'amarrage dans la cible), le retour supposé égal"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-319.count.ps",
                        (
                            "boucle {0} ⇄ {1} ≈ {2} : l'aller mesuré {3} ({4} saut(s), médiane de tes {5} "
                            "aller(s) sans retour relevé, de ta dernière collecte ou ton dernier achat à "
                            "l'amarrage dans la cible), le retour supposé égal"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-319.count.ss",
                        (
                            "boucle {0} ⇄ {1} ≈ {2} : l'aller mesuré {3} ({4} saut(s), médiane de tes {5} "
                            "aller(s) sans retour relevé, de ta dernière collecte ou ton dernier achat à "
                            "l'amarrage dans la cible), le retour supposé égal"
                        ),
                        *_args,
                    ),
                )
            )(
                (
                    prose.native(origin.name, ""),
                    prose.native(target.place.name, ""),
                    prose.native(_minutes(2.0 * one_way), ""),
                    prose.native(_minutes(one_way), ""),
                    prose.native(count, ""),
                    prose.native(len(trips), ""),
                )
            ),
            (prose.count_ref(4), prose.count_ref(5)),
        ),
    )


def _observed_cargo_route(context: ship_roles.RoleEvaluationContext) -> bool:
    """The observed cargo outfit can borrow travel measurements only without declared ranges."""
    return context.physical_cargo_outfit and all(
        context.role.field(key) == ship_roles.EvidenceValue()
        for key in ("loaded_range", "reference_load", "empty_range")
    )


def _role_problem(
    context: ship_roles.RoleEvaluationContext | None,
    measures: LoopMeasures,
    load: int | None = None,
) -> str | None:
    """Admit an explicit role once, without altering preserved declarations."""
    if context is None:
        return None
    role = context.role
    if role.reasons:
        reasons = set(role.reasons)
        if reasons <= {"reserves_exceed_capacity"}:
            return "reserves_exceed_capacity" if context.physical_cargo_outfit else "useful_capacity_unknown"
        if reasons <= {"loaded_range_reference_missing"}:
            return "loaded_range_reference_missing" if context.physical_cargo_outfit else "range_unknown"
        return "configuration_unavailable"
    if role.legacy:
        return None
    capacity = ship_role_reader.effective_capacity(context)
    if capacity is None:
        return "useful_capacity_unknown"
    if capacity <= 0:
        return "useful_capacity_zero"
    if ship_role_reader.effective_pad(context) is None:
        return "pad_unknown"
    load = capacity if load is None else load
    reserves = role.field("reserves").value
    if _observed_cargo_route(context):
        if measures.jump_range_for(role.field("model").value) is None:
            return "range_unknown"
    else:
        if context.physical_cargo_outfit and role.field("reserves") == ship_roles.EvidenceValue():
            reserves = 0
        if (
            type(load) is not int
            or load <= 0
            or type(reserves) is not int
            or not ship_roles.range_for_load(role, load + reserves).value
            or not ship_roles.range_for_load(role, reserves).value
        ):
            return "range_unknown"
    for value, strictly_positive in ((measures.jump_seconds, True), (measures.stop_seconds, False)):
        if (
            value is None
            or type(value[0]) not in (int, float)
            or not math.isfinite(value[0])
            or value[0] < 0
            or strictly_positive
            and value[0] == 0
            or type(value[1]) is not int
            or value[1] <= 0
        ):
            return "travel_time_unknown"
    return None


def _role_problem_text(problem: str) -> str:
    messages = {
        "reserves_exceed_capacity": N_("Les réserves déclarées dépassent la capacité de cette soute."),
        "loaded_range_reference_missing": N_("La portée chargée déclarée n’a pas de charge de référence."),
        "configuration_unavailable": N_(
            "Configuration de vaisseau indisponible pour ce calcul. Tes valeurs sont conservées ; "
            "choisis un équipement disponible ou une configuration déclarée."
        ),
        "useful_capacity_unknown": N_(
            "Soute utile inconnue pour cette configuration : renseigne sa capacité et ses réserves."
        ),
        "useful_capacity_zero": N_(
            "Soute utile nulle pour cette configuration : aucune cargaison ne peut être estimée."
        ),
        "pad_unknown": N_("Accès aux stations inconnu pour cette configuration : renseigne son pad."),
        "range_unknown": N_(
            "Durée de boucle inconnue pour cette configuration : renseigne ses portées et sa charge de référence."
        ),
        "travel_time_unknown": N_(
            "Durée de boucle inconnue : tes temps par saut et par escale ne sont pas encore mesurés."
        ),
    }
    return prose.text(messages[problem])


def _loop_role_problem(ctx: LoopContext, measures: LoopMeasures) -> str | None:
    """Keep the historical foreign-context protocol outside the new admission."""
    return ctx.role_problem(measures) if isinstance(ctx, LoopContext) else None


def _declared_route(
    origin: Place,
    distance: float | None,
    target: Target,
    measures: LoopMeasures,
    context: ship_roles.RoleEvaluationContext,
    load: int | None,
) -> _Route | None:
    """A conditional round trip never borrows another loadout's measured route."""
    if _role_problem(context, measures, load) is not None:
        return None
    if distance is None or type(load) is not int or load <= 0:
        return None
    reserves = context.role.field("reserves").value
    if context.physical_cargo_outfit and context.role.field("reserves") == ship_roles.EvidenceValue():
        reserves = 0
    if type(reserves) is not int:
        return None
    laden = ship_roles.range_for_load(context.role, load + reserves).value
    empty = ship_roles.range_for_load(context.role, reserves).value
    if not laden or not empty or measures.jump_seconds is None or measures.stop_seconds is None:
        return None
    outward = travel_estimates.geometric_jumps(distance, laden)
    back = travel_estimates.geometric_jumps(distance, empty)
    if outward is None or back is None:
        return None
    seconds = travel_estimates.duration(outward + back, measures.jump_seconds[0], (measures.stop_seconds[0],) * 2)
    if seconds is None:
        return None
    return _Route(
        origin,
        seconds,
        "C",
        prose.text(
            N_(
                "boucle {0} ⇄ {1} estimée à {2} sous hypothèse : {3} sauts chargés à {4} AL et {5} sauts au retour "
                "à {6} AL, temps par saut et escale issus de tes autres boucles ; route réelle inconnue"
            ),
            prose.native(origin.name, ""),
            prose.native(target.place.name, ""),
            prose.native(_minutes(seconds), ""),
            prose.native(outward, ""),
            prose.native(laden, ""),
            prose.native(back, ""),
            prose.native(empty, ""),
        ),
    )


def _estimated_route(
    origin: Place,
    distance: float | None,
    target: Target,
    measures: LoopMeasures,
    ship: str | None = None,
    *,
    maximum_range: float | None = None,
) -> _Route | None:
    """La boucle d'une route jamais faite : deux trajets de ⌈distance ÷ le saut en charge du vaisseau⌉ sauts, à ton
    temps par saut, et deux escales à ton temps par escale, mesurés sur tes boucles. Le saut est celui de `ship` à
    l'aller de tes boucles (`LoopMeasures.jump_range_for`), sinon le plus court de tes autres vaisseaux, ce qui est
    dit."""
    found = measures.jump_range_for(ship)
    if distance is None or measures.jump_seconds is None or measures.stop_seconds is None or found is None:
        return None
    reach, measured = found
    capped = maximum_range is not None and maximum_range < reach
    if capped:
        reach = maximum_range
    jumps = travel_estimates.geometric_jumps(distance, reach)
    jump, stop = measures.jump_seconds[0], measures.stop_seconds[0]
    seconds = travel_estimates.duration(jumps * 2, jump, (stop, stop)) if jumps is not None else None
    if seconds is None:
        return None
    if measured == ship:
        whose = prose.text(N_(", {0}"), prose.native(measures.ship_name(ship), ""))
    elif ship is None:
        whose = prose.text(
            N_(", le plus court de tes vaisseaux mesurés : {0}"), prose.native(measures.ship_name(measured), "")
        )
    else:
        whose = prose.text(
            N_(", mesuré sur {0} faute de mesure pour {1}"),
            prose.native(measures.ship_name(measured), ""),
            prose.native(measures.ship_name(ship), ""),
        )
    if capped:
        whose = prose.add(whose, prose.text(N_(", estimation plafonnée à la portée maximale de ce montage")))
    return _Route(
        origin,
        seconds,
        "C",
        prose.counted_text(
            (
                lambda _args: (
                    Ctx(
                        "ranking.e3-322.count.pp",
                        (
                            "boucle {0} ⇄ {1} estimée à {2} : {3} AL, {4} saut(s) par trajet à {5} s, {6} par "
                            "escale (médianes de tes {7} boucle(s) mesurée(s), sauts de {8} AL au plus en "
                            "charge{9})"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-322.count.sp",
                        (
                            "boucle {0} ⇄ {1} estimée à {2} : {3} AL, {4} saut(s) par trajet à {5} s, {6} par "
                            "escale (médianes de tes {7} boucle(s) mesurée(s), sauts de {8} AL au plus en "
                            "charge{9})"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-322.count.ps",
                        (
                            "boucle {0} ⇄ {1} estimée à {2} : {3} AL, {4} saut(s) par trajet à {5} s, {6} par "
                            "escale (médianes de tes {7} boucle(s) mesurée(s), sauts de {8} AL au plus en "
                            "charge{9})"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-322.count.ss",
                        (
                            "boucle {0} ⇄ {1} estimée à {2} : {3} AL, {4} saut(s) par trajet à {5} s, {6} par "
                            "escale (médianes de tes {7} boucle(s) mesurée(s), sauts de {8} AL au plus en "
                            "charge{9})"
                        ),
                        *_args,
                    ),
                )
            )(
                (
                    prose.native(origin.name, ""),
                    prose.native(target.place.name, ""),
                    prose.native(_minutes(seconds), ""),
                    prose.native(_num(distance), ""),
                    prose.native(jumps, ""),
                    prose.native(_num(jump), ""),
                    prose.native(_minutes(stop), ""),
                    prose.native(measures.stop_seconds[1], ""),
                    prose.native(_dec(reach, 1), ""),
                    prose.native(whose, ""),
                )
            ),
            (prose.count_ref(4), prose.count_ref(7)),
        ),
    )


def fleet_mining_trip(
    origin: Place,
    target: Place,
    measures: LoopMeasures,
    context: ship_roles.RoleEvaluationContext,
    *,
    markets: tuple[tuple[int | None, str], ...],
    site: str | None,
    rearm: bool | None,
    station: str | None,
    capacity: int,
) -> _Route | None:
    """Time only this physical plan. A different loadout or model lends a comparison at C."""
    if not markets or not context.physical_mining_outfit:
        return None
    role = context.role
    model = (role.field("model").value or "").lower()
    if not model or role.reasons:
        return None
    stop = measures.stop_seconds
    stop_time = stop[0] if stop and stop[1] > 0 and math.isfinite(stop[0]) and stop[0] >= 0 else None
    route = None
    # A declaration, including an explicitly unknown range, owns its inputs.
    if any(role.field(key).origin == "user" for key in ("loaded_range", "empty_range")):
        route = _declared_route(
            origin, _distance(origin, target), Target(target, "acquisition"), measures, context, capacity
        )
    else:
        market = markets[0][0]
        if len(markets) == 1 and market is not None and site:
            samples = measures.mining.acquisition_routes.get((origin.address, target.address, market), ())
            vehicle = role.field("vehicle").value if context.assignment == "planetary_mining" else None
            tools = role.field("tools").value
            matching = [
                sample
                for sample in samples
                if role.ship_key
                and sample.scope == role.ship_key[1]
                and sample.site.casefold() == site.casefold()
                and sample.vehicle == vehicle
                and (vehicle or (tools and sample.tools == tools))
            ]
            reference = role.reference
            observed = (
                context.fleet_ship.equipment == "observed"
                if context.fleet_ship
                else role.field("vehicle" if context.assignment == "planetary_mining" else "tools").origin == "observed"
            )
            same_model = [sample for sample in matching if sample.model == model]
            same_fit = [
                sample
                for sample in same_model
                if observed
                and reference
                and sample.sold_tons == capacity == role.field("capacity").value
                and sample.loadout == (reference.event_id, reference.timestamp)
            ]
            selected = same_fit or same_model or matching
            if selected:
                seconds = float(median(sample.seconds for sample in selected))
                donors = ", ".join(sorted({measures.ship_name(sample.model) for sample in selected}))
                returns = sum(sample.measured_return for sample in selected)
                grade = ("A" if returns == len(selected) else "B") if same_fit else "C"
                why = prose.text(N_("montage observé")) if same_fit else prose.text(N_("montage comparable"))
                route = _Route(
                    origin,
                    seconds,
                    grade,
                    prose.text(
                        N_(
                            "trajet {0} ⇄ {1} : {2}, {3} ({4}) ; trajets observés : {5}, retours mesurés : {6}. "
                            "Tout retour manquant est estimé comme l’aller (vente médiane {7} t, soute utile {8} t)"
                        ),
                        prose.native(site, ""),
                        prose.native(markets[0][1], ""),
                        prose.native(_minutes(seconds), ""),
                        prose.native(donors, ""),
                        prose.native(why, ""),
                        prose.native(len(selected), ""),
                        prose.native(returns, ""),
                        prose.native(_num(median(sample.sold_tons for sample in selected)), ""),
                        prose.native(capacity, ""),
                    ),
                )
        if route is None:
            timings = measures.jump_seconds
            if not timings or timings[1] <= 0 or stop_time is None:
                return None
            route = _estimated_route(
                origin,
                _distance(origin, target),
                Target(target, "acquisition"),
                measures,
                model,
                maximum_range=role.field("maximum_jump_range").value,
            )
    if route is None:
        return None
    extra = len(markets) - 1
    if extra:
        if stop_time is None:
            return None
        route = _Route(
            origin,
            route.seconds + extra * stop_time,
            "C",
            prose.text(
                N_("{0} ; escales supplémentaires du panier : {1} à {2} chacune (stations : {3})"),
                prose.native(route.text, ""),
                prose.native(extra, ""),
                prose.native(_minutes(stop_time), ""),
                prose.native(", ".join(name for _, name in markets), ""),
            ),
        )
    if context.assignment == "planetary_mining":
        return route
    if rearm is False and stop_time is None:
        return None
    return _mining_rearm(route, rearm, station, measures, None)


def mining_trip(
    origin: Place,
    target: Place,
    measures: LoopMeasures,
    ship: str | None = None,
    *,
    rearm: bool | None = None,
    station: str | None = None,
    commodity: str | None = None,
) -> _Route | None:
    """Le trajet d'une boucle de minage d'acquisition (2 octobre 2026) : de l'appui où l'on mine à la cible où l'on
    vend, et retour.

    Mesuré d'abord, sur tes boucles de minage de cet appui à cette cible (`mining_loops.MiningLoopMeasures.legs`),
    celles qui visaient `commodity` quand il y en a : la fin du minage au premier amarrage, la vente (ses escales et
    les trajets entre elles ; l'escale où tu as aussi racheté tes drones, quand la station a le réarmement, que tu
    l'as mesurée et qu'elle est plus longue), le retour de la cible à l'anneau, estimé comme l'aller tant qu'aucune
    boucle ne l'a fait ; la recherche des prix (des marchés consultés sans y vendre mieux) n'y entre pas. Sinon
    estimé comme une boucle de puissance jamais faite (`_estimated_route` : sauts au saut en charge de `ship`, le
    vaisseau de minage, à ton temps par saut, et deux escales à ton temps par escale, mesurés sur tes boucles ; la
    supercroisière jusqu'à l'anneau n'y est pas, l'escale mesurée la remplace).

    `rearm` : la station `station` où se rachètent les drones (une station du plan de vente) a-t-elle le réarmement ?
    Oui : ils s'y rachètent pendant la vente, sans détour ; non : le détour aux drones s'ajoute (ta médiane mesurée,
    sinon une escale de plus) ; inconnu : rien n'est ajouté, et c'est dit. None sans boucle mesurée ni position ou
    mesure pour l'estimer."""
    mining = measures.mining
    legs = mining.legs(origin.address, target.address, commodity)
    if legs is not None:
        stop = mining.sale_stop(target.address, drones=True) if rearm else None
        sale = legs.sale
        bought = ""
        if stop is not None and legs.sale_stops <= 1 and stop[0] > sale:
            # une vente en une escale : celle où les drones se rachètent aussi dure plus longtemps
            sale = stop[0]
            bought = prose.plural_text(
                Nn_(
                    " (avec l'achat des drones, médiane de tes {0} escale(s) de vente avec achat ici)",
                    " (avec l'achat des drones, médiane de tes {0} escale(s) de vente avec achat ici)",
                ),
                prose.count_ref(0),
                prose.native(stop[1], ""),
            )
        back = legs.back if legs.back is not None else legs.transit
        seconds = legs.transit + sale + back
        stops = (
            prose.plural_text(
                Nn_(" en {0} escales", " en {0} escales"), prose.count_ref(0), prose.native(legs.sale_stops, "")
            )
            if legs.sale_stops > 1
            else ""
        )
        aimed = (
            prose.text(N_(" de {0}"), prose.native(prose.term("commodity", legs.commodity), ""))
            if legs.commodity
            else ""
        )
        text = prose.add(
            prose.plural_text(
                Nn_(
                    (
                        "boucle {0} ⇄ {1} mesurée sur {2} boucle(s) de minage{3} : {4} de la fin du minage au "
                        "premier amarrage, {5} de vente{6}{7}, retour {8}"
                    ),
                    (
                        "boucle {0} ⇄ {1} mesurée sur {2} boucle(s) de minage{3} : {4} de la fin du minage au "
                        "premier amarrage, {5} de vente{6}{7}, retour {8}"
                    ),
                ),
                prose.count_ref(2),
                prose.native(origin.name, ""),
                prose.native(target.name, ""),
                prose.native(legs.loops, ""),
                prose.native(aimed, ""),
                prose.native(mining_loops.minutes(legs.transit), ""),
                prose.native(mining_loops.minutes(sale), ""),
                prose.native(stops, ""),
                prose.native(bought, ""),
                prose.native(mining_loops.minutes(back), ""),
            ),
            "" if legs.back is not None else prose.text(N_(" (estimé comme l'aller)")),
        )
        if legs.search > 0:
            text = prose.add(
                text,
                prose.plural_text(
                    Nn_(
                        " ; recherche des prix exclue ({0}, {1} marchés consultés)",
                        " ; recherche des prix exclue ({0}, {1} marchés consultés)",
                    ),
                    prose.count_ref(1),
                    prose.native(mining_loops.minutes(legs.search), ""),
                    prose.native(legs.markets, ""),
                ),
            )
        grade = "A" if legs.back is not None else "B"
        route = _Route(origin, seconds, grade, text)
    else:
        found = _estimated_route(
            origin, _distance(origin, target), Target(place=target, effect="acquisition"), measures, ship
        )
        if found is None:
            return None
        route = found
    return _mining_rearm(route, rearm, station, measures, mining)


def _mining_rearm(
    route: _Route,
    rearm: bool | None,
    station: str | None,
    measures: LoopMeasures,
    mining: mining_loops.MiningLoopMeasures | None,
) -> _Route:
    where = station or prose.text(N_("la station de vente"))
    if rearm is True:
        text = prose.text(
            N_("{0} ; drones rachetés à {1} (réarmement), sans détour"),
            prose.native(route.text, ""),
            prose.native(where, ""),
        )
        return _Route(route.origin, route.seconds, route.grade, text)
    if rearm is False:
        detour = mining.restock() if mining is not None else None
        if detour is not None:
            extra = detour[0]
            why = prose.plural_text(
                Nn_("médiane de tes {0} détour(s) mesuré(s)", "médiane de tes {0} détour(s) mesuré(s)"),
                prose.count_ref(0),
                prose.native(detour[1], ""),
            )
            grade = route.grade
        elif measures.stop_seconds is not None:
            extra = measures.stop_seconds[0]
            why = prose.text(N_("une escale de plus, estimée"))
            grade = "C"
        else:
            return route
        return _Route(
            route.origin,
            prose.add(route.seconds, extra),
            grade,
            prose.text(
                N_("{0} ; {1} sans réarmement : détour aux drones {2} ({3})"),
                prose.native(route.text, ""),
                prose.native(where, ""),
                prose.native(mining_loops.minutes(extra), ""),
                prose.native(why, ""),
            ),
        )
    if station:
        # réarmement inconnu : aucun détour compté, et c'est dit (la docstring le promettait, le texte se taisait)
        return _Route(
            route.origin,
            route.seconds,
            route.grade,
            prose.text(
                N_("{0} ; réarmement inconnu à {1} : aucun détour aux drones compté"),
                prose.native(route.text, ""),
                prose.native(station, ""),
            ),
        )
    return route


def _transport_route(
    target: Target, origins: Sequence[tuple[float | None, Place]], measures: LoopMeasures, ship: str | None = None
) -> _Route | None:
    """Le départ du transport : celui de tes boucles mesurées vers la cible (la plus rapide), sinon le plus proche."""
    measured = [route for _d, place in origins if (route := _measured_route(place, target, measures))]
    if measured:
        return min(measured, key=lambda route: route.seconds)
    distance, nearest = origins[0]
    return _estimated_route(nearest, distance, target, measures, ship)


def _unit_value(target: Target, rules: GameRules, calibration: Calibration, power: str) -> LoopFactor:
    """Ce que paie une unité livrée ici : tes livraisons ici pour cet effet, qui portent tout ce que le jeu y
    applique ; sinon une valeur au niveau sans pénalité et hors avantage d'escadron, × les pénalités de ce système
    (celles du minage, D239) × ton avantage d'escadron : tes livraisons du même effet, chacune ramenée des pénalités de
    son système, puis celles des autres effets ramenées aussi hors de leur bonus d'effet (D195), puis la base du
    fichier ; les deux dernières × le bonus de l'effet (× l'éthos et la vulnérabilité, sans objet aujourd'hui pour le
    transport). Une mesure compte ses livraisons, pas ses unités, comme les autres activités à l'action ; une valeur
    dont les pénalités ne sont pas mesurées (ici ou là où elle l'a été) descend en confiance C."""
    minimum = rules.score.min_samples
    word = _effect(target.effect)
    measures = calibration.loops
    here = measures.deliveries.get((target.place.address, target.effect or ""))
    if here is not None and here.deliveries >= minimum:
        local_args = (prose.native(_dec(here.per_unit)), prose.native(here.deliveries), prose.native(_num(here.units)))
        suffix = ""
        if here.excluded:
            suffix = prose.text(
                N_(", {0} écartée(s) : une prime d'assignation tombée au même instant"), prose.native(here.excluded)
            )
        local_args = (*local_args, prose.native(suffix))
        text = prose.counted_text(
            (
                Ctx(
                    "ranking.e3-local-delivery-whole.count.ppp",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.spp",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.psp",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.ssp",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.pps",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.sps",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.pss",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
                Ctx(
                    "ranking.e3-local-delivery-whole.count.sss",
                    "{0} mérites l'unité livrée ici ({1} livraison(s), {2} unités{3})",
                    *local_args,
                ),
            ),
            (prose.count_ref(0), prose.count_ref(1), prose.count_ref(2)),
        )
        return LoopFactor(here.per_unit, "A", text)
    penalty, penalty_text, known = target.penalty_text()
    squadron = 1.0 + max(0.0, target.merit_bonus)
    perk_bonus = prose.native(target.merit_bonus, "+.0%") if target.merit_bonus > 0 else None
    perk = prose.text(N_(", puis ton avantage d'escadron {0}"), perk_bonus) if perk_bonus is not None else ""
    effect = measures.delivery_by_effect.get(target.effect or "")
    if effect is not None and effect.deliveries >= minimum:
        value = effect.per_unit * penalty * squadron
        return LoopFactor(
            value,
            "B" if known and not effect.assumed else "C",
            prose.counted_text(
                (
                    lambda _args: (
                        Ctx(
                            "ranking.e3-337.count.ppp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.spp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.psp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.ssp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.pps",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.sps",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.pss",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-337.count.sss",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) en {3} ({4} unités), hors "
                                "avantage d'escadron{5}{6}{7}"
                            ),
                            *_args,
                        ),
                    )
                )(
                    (
                        prose.native(_dec(value), ""),
                        prose.native(_dec(effect.per_unit), ""),
                        prose.native(effect.deliveries, ""),
                        prose.native(word, ""),
                        prose.native(_num(effect.units), ""),
                        prose.native(_pooled_text(effect.systems, effect.assumed, "livraison(s)", effect.left), ""),
                        prose.native(penalty_text, ""),
                        prose.native(perk, ""),
                    )
                ),
                (prose.count_ref(0), prose.count_ref(2), prose.count_ref(4)),
            ),
        )
    multiplier = (1.0 + target.bonus) * rules.ethos(power, target.effect, TRANSPORT)
    if target.effect == "undermining":
        multiplier *= rules.vulnerability(target.power, TRANSPORT)
    multiplier *= penalty * squadron
    bonus = (
        prose.text(
            N_(" × {0} ({1} {2})"),
            prose.native(_dec(1.0 + target.bonus), ""),
            prose.native(word, ""),
            prose.native(target.bonus, "+.0%"),
        )
        if target.bonus
        else ""
    )
    neutral = measures.delivery_neutral
    if neutral is not None and neutral.deliveries >= minimum:
        # A measured delivery in another effect gives a baseline after removing its modifiers.
        value = neutral.per_unit * multiplier
        return LoopFactor(
            value,
            "C",
            prose.counted_text(
                (
                    lambda _args: (
                        Ctx(
                            "ranking.e3-339.count.ppp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.spp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.psp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.ssp",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.pps",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.sps",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.pss",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-339.count.sss",
                            (
                                "{0} mérites l'unité : {1} mesurés sur tes {2} livraison(s) d'un autre effet ({3} "
                                "unités), ramenés hors bonus d'effet et hors avantage d'escadron{4}{5}{6}{7}"
                            ),
                            *_args,
                        ),
                    )
                )(
                    (
                        prose.native(_dec(value), ""),
                        prose.native(_dec(neutral.per_unit), ""),
                        prose.native(neutral.deliveries, ""),
                        prose.native(_num(neutral.units), ""),
                        prose.native(_pooled_text(neutral.systems, neutral.assumed, "livraison(s)", neutral.left), ""),
                        prose.native(bonus, ""),
                        prose.native(penalty_text, ""),
                        prose.native(perk, ""),
                    )
                ),
                (prose.count_ref(0), prose.count_ref(2), prose.count_ref(3)),
            ),
        )
    base = rules.loops.unit_merits
    value = base * multiplier
    return LoopFactor(
        value,
        "C",
        prose.plural_text(
            Nn_(
                "{0} mérites l'unité : base du fichier de règles {1}{2}{3}{4} ({5})",
                "{0} mérites l'unité : base du fichier de règles {1}{2}{3}{4} ({5})",
            ),
            prose.count_ref(0),
            prose.native(_dec(value)),
            prose.native(base, "g"),
            prose.native(bonus),
            prose.native(penalty_text),
            prose.native(prose.text(N_(", avantage d'escadron {0}"), perk_bonus) if perk_bonus is not None else ""),
            prose.native(rules.loops.unit_source),
        ),
        from_rules=True,
    )


def quota_factor(measures: LoopMeasures, rules: GameRules) -> LoopFactor | None:
    """Unités par fenêtre : ta meilleure fenêtre de collecte à ton rang ou dans le palier d'en dessous, sinon la table
    communautaire à ton rang ; None sans rang ni collecte. Le lot qu'une montée de rang rend en plus n'y entre pas :
    il ne revient pas chaque demi-heure, et le compter doublerait à l'heure un lot tombé une fois."""
    loops = rules.loops
    window = loops.quota_window_minutes
    rank = measures.rank
    if rank is None:
        usable = list(measures.windows)
    else:
        usable = [w for w in measures.windows if w.rank is not None and rank - loops.quota_step_ranks <= w.rank <= rank]
    usable = [w for w in usable if w.quota > 0]
    if usable:
        best = max(usable, key=lambda w: (w.quota, -(w.rank or 0)))
        text = prose.plural_text(
            Nn_("quota {0} unités en {1} min", "quota {0} unités en {1} min"),
            prose.count_ref(0),
            prose.native(_num(best.quota), ""),
            prose.native(window, "g"),
        )
        text = prose.add(
            text, prose.text(N_(" au rang {0}"), prose.native(best.rank, "")) if best.rank is not None else ""
        )
        notes = [prose.text(N_("tes collectes"))]
        if best.after_rank_up:
            notes.append(
                prose.text(
                    N_("sans les {0} pris après une montée de rang, qui rend un lot à part, une fois"),
                    prose.native(_num(best.after_rank_up), ""),
                )
            )
        if rank is not None and best.rank is not None and best.rank != rank:
            notes.append(prose.text(N_("tu es au rang {0}, même palier"), prose.native(rank, "")))
        return LoopFactor(
            float(best.quota),
            "A",
            prose.text(
                N_("{0} ({1})"), prose.native(text, ""), prose.native(prose.join(prose.text(N_(" ; ")), notes), "")
            ),
        )
    units = loops.quota(rank)
    if units is None:
        return None
    return LoopFactor(
        float(units),
        "C",
        prose.plural_text(
            Nn_(
                "quota {0} unités par {1} min au rang {2} (barème du fichier de règles)",
                "quota {0} unités par {1} min au rang {2} (barème du fichier de règles)",
            ),
            prose.count_ref(0),
            prose.native(_num(units), ""),
            prose.native(window, "g"),
            prose.native(rank, ""),
        ),
        from_rules=True,
    )


def _per_ton(target: Target, price: int, rules: GameRules, calibration: Calibration, power: str) -> LoopFactor:
    """Mérites par tonne revendue ici à `price` cr/t : la loi mesurée, recalée sur tes reventes ici pour cet effet,
    puis sur celles du même effet ailleurs (ramenées au niveau sans pénalité, D239, puis à la vulnérabilité d'ici),
    sinon celle du fichier ramenée au bonus et à la vulnérabilité de la cible et à l'éthos de ta puissance ; les deux
    dernières × les pénalités de ce système (celles du minage). Une mesure compte ses reventes. Les trois sont neutres :
    l'avantage d'escadron du joueur (`Target.merit_bonus`) s'y ajoute à part, et c'est dit."""
    ceiling = float(rules.verification.flood_price_max)
    share = max(0.0, 1.0 - price / ceiling)
    measures = calibration.loops
    word = _effect(target.effect)
    minimum = rules.score.min_samples
    # la vulnérabilité ne vaut qu'en sape (`GameRules.vulnerability`)
    local = rules.vulnerability(target.power, FLOOD) if target.effect == "undermining" else 1.0
    squadron = 1.0 + max(0.0, target.merit_bonus)
    perk = (
        prose.text(N_(", avantage d'escadron {0}"), prose.native(target.merit_bonus, "+.0%"))
        if target.merit_bonus > 0
        else ""
    )
    here = measures.flood.get((target.place.address, target.effect or ""))
    if here is not None and here.sales >= minimum:
        return LoopFactor(
            here.at_zero * share * squadron,
            "A",
            prose.counted_text(
                (
                    lambda _args: (
                        Ctx(
                            "ranking.e3-349.count.pp",
                            (
                                "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                                "ici ({4} t){5}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-349.count.sp",
                            (
                                "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                                "ici ({4} t){5}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-349.count.ps",
                            (
                                "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                                "ici ({4} t){5}"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-349.count.ss",
                            (
                                "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                                "ici ({4} t){5}"
                            ),
                            *_args,
                        ),
                    )
                )(
                    (
                        prose.native(_dec(here.at_zero * share * squadron), ""),
                        prose.native(_dec(here.at_zero, 3), ""),
                        prose.native(ceiling, "g"),
                        prose.native(here.sales, ""),
                        prose.native(_num(here.tons), ""),
                        prose.native(perk, ""),
                    )
                ),
                (prose.count_ref(0), prose.count_ref(3)),
            ),
        )
    penalty, penalty_text, known = target.penalty_text()
    effect = measures.flood_by_effect.get(target.effect or "")
    if effect is not None and effect.sales >= minimum:
        # regroupée par effet, la loi est au niveau sans pénalité et, en sape, hors vulnérabilité (`flood_values`) :
        # les pénalités et la vulnérabilité d'ici s'y rendent
        value = effect.at_zero * local * penalty * share * squadron
        text = prose.counted_text(
            (
                lambda _args: (
                    Ctx(
                        "ranking.e3-350.count.pp",
                        (
                            "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                            "en {4} ({5} t){6}"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-350.count.sp",
                        (
                            "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                            "en {4} ({5} t){6}"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-350.count.ps",
                        (
                            "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                            "en {4} ({5} t){6}"
                        ),
                        *_args,
                    ),
                    Ctx(
                        "ranking.e3-350.count.ss",
                        (
                            "{0} mérite(s) la tonne : loi {1} × (1 − prix ÷ {2}) recalée sur tes {3} revente(s) "
                            "en {4} ({5} t){6}"
                        ),
                        *_args,
                    ),
                )
            )(
                (
                    prose.native(_dec(value), ""),
                    prose.native(_dec(effect.at_zero, 3), ""),
                    prose.native(ceiling, "g"),
                    prose.native(effect.sales, ""),
                    prose.native(word, ""),
                    prose.native(_num(effect.tons), ""),
                    prose.native(_pooled_text(effect.systems, effect.assumed, "revente(s)", effect.left), ""),
                )
            ),
            (prose.count_ref(0), prose.count_ref(3)),
        )
        if target.effect == "undermining":
            text = prose.add(text, prose.text(N_(", hors vulnérabilité")))
            if local != 1.0:
                text = prose.add(
                    text,
                    prose.text(
                        N_(", × {0} ({1} est vulnérable au marché inondé)"),
                        prose.native(_dec(local, 1), ""),
                        prose.native(target.power, ""),
                    ),
                )
        return LoopFactor(
            value, "B" if known and not effect.assumed else "C", prose.add(prose.add(text, penalty_text), perk)
        )
    loops = rules.loops
    law = rules.verification.flood_merits_at_zero
    factor = (1.0 + target.bonus) / (1.0 + rules.bonus(power, loops.flood_law_effect))
    # celle de la loi se retire, celle d'ici s'ajoute
    measured = rules.vulnerability(loops.flood_law_power, FLOOD) if loops.flood_law_effect == "undermining" else 1.0
    factor *= local / measured
    # la loi a été mesurée sans éthos du marché inondé (fichier de règles) : celui de ta puissance s'y ajoute
    ethos = rules.ethos(power, target.effect, FLOOD)
    factor *= ethos
    at_zero = law * factor
    value = at_zero * penalty * share * squadron
    # la loi du fichier est celle d'un joueur sans avantage d'escadron, au niveau sans pénalité : le tien et les
    # pénalités d'ici s'y ajoutent à part
    text = prose.plural_text(
        Nn_(
            "{0} mérite(s) la tonne : loi du fichier de règles {1} × (1 − prix ÷ {2}), mesurée contre {3} en {4}",
            "{0} mérite(s) la tonne : loi du fichier de règles {1} × (1 − prix ÷ {2}), mesurée contre {3} en {4}",
        ),
        prose.count_ref(0),
        prose.native(_dec(value), ""),
        prose.native(_dec(law, 3), ""),
        prose.native(ceiling, "g"),
        prose.native(loops.flood_law_power, ""),
        prose.native(_effect(loops.flood_law_effect), ""),
    )
    if abs(factor - 1.0) > 1e-9:
        what = prose.add(
            prose.text(N_("au bonus et à la vulnérabilité d'ici")),
            prose.text(N_(" et à l'éthos de ta puissance")) if ethos != 1.0 else "",
        )
        text = prose.add(
            text, prose.text(N_(", ramenée {0} (×{1})"), prose.native(what, ""), prose.native(_dec(factor), ""))
        )
    return LoopFactor(value, "C", prose.add(prose.add(text, penalty_text), perk), from_rules=True)


def _flood_origins(
    target: Target, ctx: LoopContext, rules: GameRules, measures: LoopMeasures
) -> list[tuple[Place, float | None]]:
    """The same bounded measured/nearby origin candidates used for pricing and its provenance."""
    candidates: list[tuple[Place, float | None]] = []
    measured: dict[int, list[float]] = {}
    for loop in measures.loops:
        if loop.target == target.place.address and loop.origin != target.place.address:
            measured.setdefault(loop.origin, []).append(loop.seconds)
    for trip in measures.trips:  # un aller sans retour : la boucle vaut deux allers (D240)
        if trip.target == target.place.address and trip.origin != target.place.address and trip.origin not in measured:
            measured.setdefault(trip.origin, []).append(2.0 * trip.seconds)
    names = {loop.origin: loop.origin_name for loop in (*measures.loops, *measures.trips)}
    for address in sorted(measured, key=lambda a: median(measured[a])):
        place = ctx.by_address.get(address) or Place(address, names.get(address, str(address)))
        candidates.append((place, _distance(place, target.place)))
    around: list[tuple[float, Place]] = []
    for place in ctx.own:
        distance = _distance(place, target.place)
        if place.address != target.place.address and distance is not None:
            around.append((distance, place))
    # les plus proches seulement : trier tout ton territoire pour chaque cible coûterait cher sur une grande table
    nearest = heapq.nsmallest(rules.loops.flood_origin_candidates, around, key=lambda item: (item[0], item[1].name))
    candidates.extend((place, distance) for distance, place in nearest)
    return candidates


def _flood_origin(
    target: Target,
    quotes: Sequence[Offer],
    ctx: LoopContext,
    rules: GameRules,
    measures: LoopMeasures,
    *,
    origins: Sequence[tuple[Place, float | None]] | None = None,
) -> tuple[Offer, Offer, _Route] | None:
    """Choose the best eligible purchase and round trip by the hourly return on the load available."""
    seen: set[int] = set()
    ceiling = float(rules.verification.flood_price_max)
    best: tuple[tuple, Offer, Offer, _Route] | None = None
    load = getattr(ctx, "capacity", None) or 1
    origins = origins if origins is not None else _flood_origins(target, ctx, rules, measures)
    for place, distance in origins:
        if place.address in seen:
            continue
        seen.add(place.address)
        good = _available_good(quotes, ctx, place.address, load, ceiling)
        if good is None:
            continue
        route = _context_route(ctx, place, distance, target, measures)
        if route is None:
            continue
        # à rendement égal, la boucle mesurée l'emporte sur celle d'un aller, qui l'emporte sur l'estimée
        quote, bought = good
        key = _purchase_key(quote, bought, load, route, ceiling)
        if best is None or key > best[0]:
            best = (key, good[0], good[1], route)
    return None if best is None else best[1:]


def _flood_market_selections(
    target: Target,
    quotes: Sequence[Offer],
    ctx: LoopContext,
    rules: GameRules,
    measures: LoopMeasures,
    origin: Place | None = None,
    *,
    origins: Sequence[tuple[Place, float | None]] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Choices at the target, retained origin and eligible rejected origins, never the global map."""
    if ctx.conn is None:
        return ()
    places = [("target", target.place)]
    if origin is not None:
        places.append(("origin", origin))
    if quotes:
        origins = origins if origins is not None else _flood_origins(target, ctx, rules, measures)
        for place, distance in origins:
            if not ctx.selection.excluded(place.address):
                continue
            if _cheap_good(quotes, ctx.excluded_supplies(place.address)) is None:
                continue
            route = _context_route(ctx, place, distance, target, measures)
            if route is not None:
                places.append(("origin", place))
    return ctx.market_selections(places)


def _cheap_good(quotes: Sequence[Offer], supplies: Mapping[str, Offer]) -> tuple[Offer, Offer] | None:
    """Le bien le moins cher à la vente dans la cible parmi ceux que le départ vend : (prix ici, prix au départ)."""
    for quote in quotes:
        if quote.commodity in supplies:
            return quote, supplies[quote.commodity]
    return None


def _buy_tons(offer: Offer, load: float) -> float:
    return load if offer.stock is None else min(offer.stock, load)


def _purchase_key(quote: Offer, bought: Offer, load: float, route: _Route, ceiling: float) -> tuple:
    """Within one target, the credit outlay only breaks otherwise equivalent merit rates."""
    tons = _buy_tons(bought, load)
    return (
        (ceiling - quote.price) * tons * (3600.0 / route.seconds),
        -GRADES.index(route.grade),
        bought.stock is not None,
        -route.seconds,
        -tons * bought.price,
    )


def _available_good(quotes: Sequence[Offer], ctx: LoopContext, address: int, load: float, ceiling: float):
    if not isinstance(ctx, LoopContext):
        return _cheap_good(quotes, ctx.supplies(address))
    supplies = ctx._supplies(address, excluded=False)
    best = None
    best_key = None
    for quote in quotes:
        for bought in supplies.get(quote.commodity, ()):
            tons = _buy_tons(bought, load)
            key = ((ceiling - quote.price) * tons, bought.stock is not None, -tons * bought.price)
            if best_key is None or key > best_key:
                best_key, best = key, (quote, bought)
    return best


def _combined_origin(
    target: Target, ctx: LoopContext, rules: GameRules, measures: LoopMeasures, carried: dict, quotes: Sequence[Offer]
) -> tuple[_Route, Offer, Offer] | None:
    """Maximize the cargo actually carried after loading this origin's Powerplay quota."""
    transport = carried["route"]
    origins = carried["origins"]  # eligible for this effect, ordered by distance
    quota = carried["quota_rate"]
    capacity = ctx.capacity
    ceiling = rules.verification.flood_price_max
    context = getattr(ctx, "role_context", None)
    measured = set()
    if context is None or context.role.legacy:
        measured = {r.origin for r in (*measures.loops, *measures.trips) if r.target == target.place.address}
    elif quota / (3600.0 / transport.seconds) >= capacity:
        return None  # even the fastest accessible departure fills the hold with reports
    # Measured durations can decrease with distance. Price them before using the
    # distance bound on the remaining (estimated) travel times.
    groups = ((origins, True),)
    if measured:
        groups = (
            ([entry for entry in origins if entry[1].address in measured], False),
            ((entry for entry in origins if entry[1].address not in measured), True),
        )
    best = None
    best_key = None
    possible = None
    # Nearby departures usually settle the comparison; the indexed territory
    # lookup pays off only when a large remainder is still competitive.
    index_after = rules.loops.flood_origin_candidates
    use_index = isinstance(ctx, LoopContext) and ctx.conn is not None and len(origins) > 2 * index_after
    max_price_factor = ceiling - min(q.price for q in quotes)
    for group, monotone in groups:
        for index, (distance, place) in enumerate(group):
            if use_index and monotone and index == index_after:
                states = tuple(rules.loops.origins.get(target.effect or "", ()))
                for i, quote in enumerate(quotes):
                    sellers = ctx._possible_suppliers(states, quote.commodity)
                    if sellers:
                        quotes = quotes[i:]
                        max_price_factor = ceiling - quote.price
                        possible = sellers if len(quotes) == 1 else None
                        break
                else:
                    break
            if possible is not None and place.address not in possible:
                continue
            route = (
                transport
                if place.address == transport.origin.address
                else _context_route(ctx, place, distance, target, measures)
            )
            if route is None:
                continue
            frequency = 3600.0 / route.seconds
            room = capacity - quota / frequency
            # All combined loops deliver the same units/hour. A full remaining hold
            # bought without a stock limit and sold at the cheapest target quote
            # bounds the extra merits. Equal rates can still have a cheaper purchase.
            upper = (max_price_factor * room) * frequency
            if room <= 0 or best_key is not None and upper < best_key[0]:
                if monotone:
                    break
                continue
            good = _available_good(quotes, ctx, place.address, room, ceiling)
            if good is None:
                continue
            quote, bought = good
            key = _purchase_key(quote, bought, room, route, ceiling)
            if best_key is None or key > best_key:
                best, best_key = (route, quote, bought), key
    return best


def _stock_text(detail: str, bought: Offer, load: float) -> str:
    if bought.stock is None:
        return prose.add(detail, prose.text(N_(" ; stock à l’achat inconnu, charge disponible supposée")))
    if bought.stock < load:
        return prose.add(
            detail, prose.text(N_(" ; achat limité au stock relevé de {0} t"), prose.native(bought.stock, ""))
        )
    return detail


def _context_route(
    ctx: LoopContext,
    place: Place,
    distance: float | None,
    target: Target,
    measures: LoopMeasures,
) -> _Route | None:
    if isinstance(ctx, LoopContext):
        return ctx.route(place, distance, target, measures)
    # Preserve the old, intentionally narrow duck protocol for foreign contexts.
    ship = ctx.ship.key if ctx.ship is not None else None
    return _measured_route(place, target, measures) or _estimated_route(place, distance, target, measures, ship)


def _cargo_plan(
    route: _Route,
    target: Target,
    units: float,
    goods: float = 0,
    bought: Offer | None = None,
    sold: Offer | None = None,
) -> dict[str, Any]:
    """Quantities and costs per rotation, on the same route used by the score."""
    plan = {
        "origin_system": route.origin.name,
        "destination_system": target.place.name,
        "duration_seconds": route.seconds,
        "cargo_tons": units + goods,
        "powerplay_units": units,
    }
    if bought is not None and sold is not None:
        plan.update(
            commodity=sold.commodity,
            buy_station=bought.station,
            buy_price=bought.price,
            sell_station=sold.station,
            sell_price=sold.price,
            goods_tons=goods,
            purchase_cost=goods * bought.price,
            buy_stock=bought.stock,
        )
        if bought.market_id is not None:
            plan.update(buy_market_id=bought.market_id, buy_confirmed_at=bought.confirmed_at, buy_pad=bought.pad)
        if sold.market_id is not None:
            plan.update(sell_market_id=sold.market_id, sell_confirmed_at=sold.confirmed_at, sell_pad=sold.pad)
    return plan


def loop_lines(
    target: Target,
    ctx: LoopContext,
    rules: GameRules,
    calibration: Calibration,
    *,
    flood_context: LoopContext | None = None,
    flood_target: Target | None = None,
    transport_enabled: bool = True,
    flood_enabled: bool = True,
) -> list[LoopLine]:
    """Les lignes des boucles de puissance ici : le transport seul, le marché inondé seul, et la boucle combinée
    quand le départ des marchandises vend aussi un bien que la cible cote à bas prix. Une ligne sans chiffre dit ce qui
    manque ; une activité qui ne paie pas pour cet effet n'a pas de ligne."""
    lines: list[LoopLine] = []
    transport = rules.activities.get(TRANSPORT)
    flood = rules.activities.get(FLOOD)
    flood_ctx = flood_context if flood_context is not None else ctx
    flood_at = flood_target if flood_target is not None else target
    capacity = ctx.capacity
    ceiling = rules.verification.flood_price_max
    window = rules.loops.quota_window_minutes
    carried: dict[str, Any] | None = None  # ce que le transport a chiffré, pour la ligne combinée
    transport_problem = _loop_role_problem(ctx, calibration.loops) if transport_enabled else None
    flood_problem = _loop_role_problem(flood_ctx, calibration.loops) if flood_enabled else None
    if (
        transport_enabled
        and transport is not None
        and transport.pays(target.effect, target.power)
        and (target.station or transport_problem is not None)
    ):
        line, carried = _transport_line(target, ctx, rules, calibration, prose.term("activity", TRANSPORT))
        lines.append(line)
    quotes: list[Offer] = []
    flood_pays = (
        flood_enabled
        and flood is not None
        and flood.pays(flood_at.effect, flood_at.power)
        and (flood_at.station or flood_problem is not None)
    )
    if flood is not None and flood_pays:
        if flood_problem is not None:
            lines.append(_flood_line(flood_at, (), flood_ctx, rules, calibration, prose.term("activity", FLOOD)))
        elif flood_at.effect == "acquisition" and flood.acquisition_conflict_only and not flood_at.in_conflict:
            reason = prose.term_text(
                N_("⊘ en acquisition, le marché inondé ne paie que dans un système en conflit"),
                N_("⊘ en {0}, le marché inondé ne paie que dans un système en conflit"),
                bindings=(("effect", "acquisition"),),
            )
            lines.append(
                LoopLine(
                    FLOOD,
                    prose.term("activity", FLOOD),
                    None,
                    None,
                    reason,
                    blocked=CONFLICT_BLOCK,
                    unavailable=CONFLICT_BLOCK,
                )
            )
            flood_pays = False
        else:
            quotes = flood_ctx.quotes(flood_at.place.address, ceiling)
            lines.append(_flood_line(flood_at, quotes, flood_ctx, rules, calibration, prose.term("activity", FLOOD)))
    if (
        carried is None
        or not flood_pays
        or not quotes
        or not capacity
        or flood_at != target
        or flood_ctx is not ctx
        and (not isinstance(ctx, LoopContext) or not ctx.same_configuration(flood_ctx))
    ):
        return lines
    combined = _combined_origin(target, ctx, rules, calibration.loops, carried, quotes)
    if combined is None:
        route = carried["route"]
        if carried["quota_rate"] >= capacity * (3600.0 / route.seconds):
            return lines
        if ctx.conn is not None and _cheap_good(quotes, ctx.excluded_supplies(route.origin.address)) is not None:
            origin_facts = ctx.market_selections((("origin", route.origin),))
            lines = [
                replace(
                    line,
                    market_selections=tuple(
                        {
                            (fact["role"], fact["system_address"]): fact
                            for fact in (*line.market_selections, *origin_facts)
                        }.values()
                    ),
                )
                if line.key == FLOOD
                else line
                for line in lines
            ]
        return lines
    route, quote, bought = combined
    loops_per_hour = 3600.0 / route.seconds
    reports = carried["quota_rate"]
    units_per_loop = reports / loops_per_hour
    room = capacity - units_per_loop
    per_ton = _per_ton(target, quote.price, rules, calibration, ctx.power)
    per_loop = _buy_tons(bought, room)
    goods = per_loop * loops_per_hour
    if goods <= 0 or per_ton.value <= 0:
        return lines  # la soute ne se remplit que de marchandises Powerplay : la ligne du transport suffit
    value: LoopFactor = carried["value"]
    merits = prose.add(reports * value.value, goods * per_ton.value)
    grades = [value.grade, route.grade, per_ton.grade, carried["quota"].grade]
    detail = prose.counted_text(
        (
            lambda _args: (
                Ctx(
                    "ranking.e3-358.count.pp",
                    (
                        "{0}, {1} boucles à l'heure : {2} unités à l'heure (quota de {3} par {4} min) à {5}, "
                        "le reste en {6}, {7} t à l'heure à {8} ({9} cr/t à {10}, achetés {11} cr/t à {12}, "
                        "{13}) ; {14} ; {15} ; {16} ; {17} ; achat {18} cr par boucle, hors score"
                    ),
                    *_args,
                ),
                Ctx(
                    "ranking.e3-358.count.sp",
                    (
                        "{0}, {1} boucles à l'heure : {2} unités à l'heure (quota de {3} par {4} min) à {5}, "
                        "le reste en {6}, {7} t à l'heure à {8} ({9} cr/t à {10}, achetés {11} cr/t à {12}, "
                        "{13}) ; {14} ; {15} ; {16} ; {17} ; achat {18} cr par boucle, hors score"
                    ),
                    *_args,
                ),
                Ctx(
                    "ranking.e3-358.count.ps",
                    (
                        "{0}, {1} boucles à l'heure : {2} unités à l'heure (quota de {3} par {4} min) à {5}, "
                        "le reste en {6}, {7} t à l'heure à {8} ({9} cr/t à {10}, achetés {11} cr/t à {12}, "
                        "{13}) ; {14} ; {15} ; {16} ; {17} ; achat {18} cr par boucle, hors score"
                    ),
                    *_args,
                ),
                Ctx(
                    "ranking.e3-358.count.ss",
                    (
                        "{0}, {1} boucles à l'heure : {2} unités à l'heure (quota de {3} par {4} min) à {5}, "
                        "le reste en {6}, {7} t à l'heure à {8} ({9} cr/t à {10}, achetés {11} cr/t à {12}, "
                        "{13}) ; {14} ; {15} ; {16} ; {17} ; achat {18} cr par boucle, hors score"
                    ),
                    *_args,
                ),
            )
        )(
            (
                prose.native(ctx.hold_text(), ""),
                prose.native(_dec(3600.0 / route.seconds, 1), ""),
                prose.native(_num(reports), ""),
                prose.native(_num(carried["quota"].value), ""),
                prose.native(window, "g"),
                prose.native(_dec(value.value), ""),
                prose.native(prose.term("commodity", quote.commodity), ""),
                prose.native(_num(goods), ""),
                prose.native(_dec(per_ton.value), ""),
                prose.native(quote.price, ""),
                prose.native(quote.station, ""),
                prose.native(bought.price, ""),
                prose.native(bought.station, ""),
                prose.native(route.origin.name, ""),
                prose.native(value.text, ""),
                prose.native(carried["quota"].text, ""),
                prose.native(per_ton.text, ""),
                prose.native(route.text, ""),
                prose.native(_num(per_loop * bought.price), ""),
            )
        ),
        (prose.count_ref(1), prose.count_ref(2)),
    )
    lines.append(
        LoopLine(
            COMBINED,
            prose.term("activity", COMBINED),
            round(merits, 1),
            "C" if bought.stock is None else worst(grades),
            _stock_text(detail, bought, room),
            (TRANSPORT, FLOOD),
            source="rules" if value.from_rules or carried["quota"].from_rules or per_ton.from_rules else "measured",
            market_selections=ctx.market_selections((("target", target.place), ("origin", route.origin))),
            plan=_cargo_plan(route, target, units_per_loop, per_loop, bought, quote),
        )
    )
    return lines


def _transport_line(
    target: Target, ctx: LoopContext, rules: GameRules, calibration: Calibration, label: str
) -> tuple[LoopLine, dict[str, Any] | None]:
    """Transporter des marchandises Powerplay : unités à l'heure (le plus petit du quota et de la soute × boucles à
    l'heure) × valeur d'une unité."""

    def missing(reason: str, code: str) -> tuple[LoopLine, None]:
        return LoopLine(TRANSPORT, label, None, None, reason, unavailable=code), None

    measures = calibration.loops
    if (problem := _loop_role_problem(ctx, measures)) is not None:
        return missing(_role_problem_text(problem), problem)
    origins = ctx.origins_for(target, rules) if isinstance(ctx, LoopContext) else _origins(target, ctx, rules)
    if not origins:
        state_values = [prose.term("pp_state", s) for s in rules.loops.origins.get(target.effect or "", ())]
        states = prose.join(prose.text(N_(" ni ")), state_values)
        if target.effect == "acquisition":
            # en acquisition, les marchandises partent d'un système d'appui à portée (règle du jeu) : il n'y en a pas
            reason = prose.term_text(
                N_("⊘ en acquisition, aucun {0} de ta puissance à portée d'appui d'où partir"),
                N_("⊘ en {1}, aucun {0} de ta puissance à portée d'appui d'où partir"),
                prose.native(states if state_values else prose.text(N_("système")), ""),
                bindings=(("effect", "acquisition"),),
            )
            return LoopLine(
                TRANSPORT, label, None, None, reason, blocked=OUT_OF_RANGE_BLOCK, unavailable=OUT_OF_RANGE_BLOCK
            ), None
        return missing(
            prose.text(
                N_("aucun système de départ connu pour cet effet ({0} de ta puissance)"),
                prose.native(states if state_values else prose.text(N_("aucun état")), ""),
            ),
            "no_origin",
        )
    origin_pad_status = None
    origin_pad = None
    if isinstance(ctx, LoopContext) and ctx.role_context is not None and not ctx.role_context.role.legacy:
        # Declared and physical estimates are monotone with distance. The first usable
        # origin is also the fastest, including ties due to whole jumps.
        route = None
        has_access = False
        for distance, place in origins:
            if ctx.role_context.physical_cargo_outfit:
                origin_pad, uncertain = ctx._origin_pads(place.address)
                fits = PAD_RANK.get(origin_pad, -1) >= ctx._pad_rank()
                if not fits and not uncertain:
                    continue
                origin_pad_status = "documented" if fits else "unknown"
            has_access = True
            route = ctx.route(place, distance, target, measures)
            if route is not None:
                break
        if not has_access:
            return missing(
                prose.text(N_("aucun départ connu avec un port accessible à ce vaisseau")), "no_accessible_origin"
            )
    else:
        route = _transport_route(target, origins, measures, ctx.ship.key if ctx.ship is not None else None)
    if route is None:
        return missing(
            prose.text(
                N_(
                    "durée de boucle inconnue : aucune boucle mesurée dans tes journaux (amarrage de "
                    "collecte, livraison, retour), ni position pour l'estimer"
                )
            ),
            "route_unknown",
        )
    quota = quota_factor(measures, rules)
    if quota is None:
        return missing(
            prose.text(N_("quota inconnu : ni collecte ni rang Powerplay dans tes journaux")), "quota_unknown"
        )
    if not ctx.capacity:
        return missing(
            prose.text(N_("soute du vaisseau inconnue : aucun Loadout dans tes journaux")), "useful_capacity_unknown"
        )
    value = _unit_value(target, rules, calibration, ctx.power)
    window = rules.loops.quota_window_minutes
    loops_per_hour = 3600.0 / route.seconds
    hold = ctx.capacity * loops_per_hour
    quota_rate = quota.value * 60.0 / window
    units = min(hold, quota_rate)
    binding = quota_rate < hold
    grades = prose.add([value.grade, route.grade], [quota.grade] if binding else [])
    bound = (
        prose.text(N_("le quota borne à {0}"), prose.native(_num(units), ""))
        if binding
        else prose.text(N_("c'est la soute qui borne, pas le quota"))
    )
    detail = prose.plural_text(
        Nn_(
            (
                "{0} ; {1}, soit {2} à l'heure hors lots des montées de rang ; {3} ; {4} : {5} unités "
                "à l'heure possibles, {6}"
            ),
            (
                "{0} ; {1}, soit {2} à l'heure hors lots des montées de rang ; {3} ; {4} : {5} unités "
                "à l'heure possibles, {6}"
            ),
        ),
        prose.count_ref(5),
        prose.native(value.text, ""),
        prose.native(quota.text, ""),
        prose.native(_num(quota_rate), ""),
        prose.native(route.text, ""),
        prose.native(ctx.hold_text(), ""),
        prose.native(_num(hold), ""),
        prose.native(bound, ""),
    )
    plan = _cargo_plan(route, target, units / loops_per_hour)
    if origin_pad_status:
        plan.update(origin_pad_status=origin_pad_status, origin_known_pad=origin_pad, required_pad=ctx.required_pad)
    if origin_pad_status == "unknown":
        detail = prose.add(
            detail,
            prose.text(
                N_(" ; amarrage à confirmer au départ : aucun pad {0} ou plus grand relevé à {1}"),
                prose.native(ctx.required_pad, ""),
                prose.native(route.origin.name, ""),
            ),
        )
    line = LoopLine(
        TRANSPORT,
        label,
        round(units * value.value, 1),
        worst(grades),
        detail,
        source="rules" if value.from_rules or quota.from_rules else "measured",
        plan=plan,
    )
    return line, {"route": route, "origins": origins, "quota": quota, "quota_rate": quota_rate, "value": value}


def _flood_line(
    target: Target,
    quotes: Sequence[Offer],
    ctx: LoopContext,
    rules: GameRules,
    calibration: Calibration,
    label: str,
) -> LoopLine:
    """Inonder le marché : soute × boucles à l'heure × mérites par tonne du bien le moins cher que la cible cote."""
    if (problem := _loop_role_problem(ctx, calibration.loops)) is not None:
        return LoopLine(FLOOD, label, None, None, _role_problem_text(problem), unavailable=problem)
    ceiling = rules.verification.flood_price_max
    if not quotes:
        return LoopLine(
            FLOOD,
            label,
            None,
            None,
            prose.text(N_("aucun bien coté {0} cr/t au plus ici (marchés relevés)"), prose.native(ceiling, "")),
            market_selections=ctx.market_selections((("target", target.place),)),
            unavailable="no_target_quote",
        )
    measures = calibration.loops
    origins = (
        ctx.origins_for(target, rules, measures)
        if isinstance(ctx, LoopContext)
        else _flood_origins(target, ctx, rules, measures)
    )
    choice = _flood_origin(target, quotes, ctx, rules, measures, origins=origins)
    if choice is None:
        return LoopLine(
            FLOOD,
            label,
            None,
            None,
            prose.text(
                N_(
                    "aucun de tes systèmes proches ne vend un bien que la cible cote {0} cr/t au plus "
                    "(marchés relevés), ou durée de boucle inconnue (ni boucle mesurée dans tes journaux, "
                    "ni position pour l'estimer)"
                ),
                prose.native(ceiling, ""),
            ),
            market_selections=_flood_market_selections(target, quotes, ctx, rules, measures, origins=origins),
            unavailable="no_flood_route",
        )
    quote, bought, route = choice
    origin = route.origin
    if not ctx.capacity:
        return LoopLine(
            FLOOD,
            label,
            None,
            None,
            prose.text(N_("soute du vaisseau inconnue : aucun Loadout dans tes journaux")),
            market_selections=_flood_market_selections(target, quotes, ctx, rules, measures, origin, origins=origins),
            unavailable="useful_capacity_unknown",
        )
    per_ton = _per_ton(target, quote.price, rules, calibration, ctx.power)
    load = _buy_tons(bought, ctx.capacity)
    tons = load * 3600.0 / route.seconds
    detail = prose.text(
        N_(
            "{0} à {1} cr/t ({2}), acheté {3} cr/t à {4} ({5}) : {6} ; {7} ; {8} : {9} t à "
            "l'heure ; achat {10} cr par boucle, hors score"
        ),
        prose.native(prose.term("commodity", quote.commodity), ""),
        prose.native(quote.price, ""),
        prose.native(quote.station, ""),
        prose.native(bought.price, ""),
        prose.native(origin.name, ""),
        prose.native(bought.station, ""),
        prose.native(per_ton.text, ""),
        prose.native(route.text, ""),
        prose.native(ctx.hold_text(), ""),
        prose.native(_num(tons), ""),
        prose.native(_num(load * bought.price), ""),
    )
    return LoopLine(
        FLOOD,
        label,
        round(tons * per_ton.value, 1),
        "C" if bought.stock is None else worst([per_ton.grade, route.grade]),
        _stock_text(detail, bought, ctx.capacity),
        source="rules" if per_ton.from_rules else "measured",
        market_selections=_flood_market_selections(target, quotes, ctx, rules, measures, origin, origins=origins),
        plan=_cargo_plan(route, target, 0, load, bought, quote),
    )
