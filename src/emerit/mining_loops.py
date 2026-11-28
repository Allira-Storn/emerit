# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Measure mining loops from the journals, from departure for the extraction site through the final sale.

Group extraction sessions with their ore sales. Record limpets purchased, sold, synthesized, launched or
ejected, reconcile the inventory with subsequent ship cargo reports and calculate consumption per refined tonne.
Track reconnections, collector flight time and periods when the game was loading. Separate mining, journeys,
sale stops, restocking, price checks and time spent on foot. An additional sale stop belongs to the measured
route when it supplies a better buyer for some of the basket. Price checks, reconnections and startup time are
excluded from the planned loop duration.

The estimates use hold_plan for limpet capacity and MiningLoopMeasures.legs for travel between an extraction
system and an acquisition target. Include the sale stop and any separate restock detour. Prefer loops for the
principal refined commodity, as different baskets in the same ring can have different limpet use and travel
requirements.
"""

from __future__ import annotations

import bisect
import json
import math
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from statistics import median
from typing import Any

from emerit import mining_attribution, terms
from emerit import rank_prose as prose
from emerit.i18n import N_, Nn_
from emerit.msg import Ctx
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.rules import DroneRules, GameRules, RhinoRules, merits_before_advantage
from emerit.storage import repo

# les parts du temps d'une boucle ; l'estimation ne compte que les premières
PHASES = (
    "return",
    "restock",
    "mining",
    "between",
    "transit",
    "sale",
    "start",
    "reconnect",
    "search",
    "foot",
    "other",
)
COUNTED = frozenset({"return", "restock", "mining", "between", "transit", "sale"})
PHASE_WORDS = {
    "return": N_("retour à l'anneau"),
    "restock": N_("détour aux drones"),
    "mining": N_("minage"),
    "between": N_("entre sessions"),
    "transit": N_("trajet jusqu'à la vente"),
    "sale": N_("vente"),
    "start": N_("début de partie"),
    "reconnect": N_("reconnexion"),
    "search": N_("recherche des prix"),
    "foot": N_("à pied à quai"),
    "other": N_("pause"),
}
# le rôle d'une escale dans la boucle (`Stop.role`) et la part du temps où elle compte
SELLING = frozenset({"sale", "extra"})
ROLE_PHASES = {
    "sale": "sale",
    "extra": "sale",
    "search": "search",
    "drones": "restock",
    "other": "other",
    "before": "other",
}
# une soute qui raffine moins ne dit rien d'un rythme de drones (un reliquat raffiné en quittant l'anneau)
MIN_TONS = 20
SALE_WINDOW = timedelta(hours=24)


def _num(value: float) -> str:
    return prose.legacy_decimal_replace(prose.native(value, ",.0f"), ",", " ")


def _dec(value: float, digits: int = 1) -> str:
    return prose.legacy_decimal_replace(prose.native(value, f".{digits}f"), ".", ",")


def minutes(seconds: float) -> str:
    """« 6,4 min », « 44 min » : une durée de boucle."""
    value = seconds / 60.0
    return (
        prose.text(N_("{0} min"), prose.native(value, ".0f"))
        if value >= 10
        else prose.text(N_("{0} min"), prose.native(_dec(value)))
    )


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# --- ce que d'autres foreuses donneraient au Rhino --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RigProjection:
    """Tes sorties mesurées du Rhino (`[mining.rhino]`) et ce que d'autres foreuses en feraient : le débit d'une sortie,
    de la sortie du véhicule à son retour à bord, tes foreuses d'ordinaire (lues au rythme des récoltes), le débit d'une
    foreuse, puis N foreuses × ce débit, de 1 à `max_rigs`. L'extrapolation suppose que chaque foreuse est relevée à
    temps et que les gisements suivent. Quand le débit augmente, le Rhino doit vider sa soute plus souvent."""

    sessions: int
    rigs: int
    tons_per_hour: float
    per_rig: float
    projected: tuple[tuple[int, float], ...]
    # D217 : le débit lu au travail (de la première à la dernière tonne d'une sortie), tes foreuses à la dernière
    # sortie, et l'installation que chaque sortie ajoute
    at_work: bool = False
    setup_seconds: float | None = None

    def rate(self, rigs: int) -> float | None:
        """Le débit extrapolé à `rigs` foreuses, None hors de 1 à `max_rigs`."""
        return next((value for count, value in self.projected if count == rigs), None)


def rig_projection(summary: Any, rules: RhinoRules) -> RigProjection | None:
    """Estimate Rhino throughput from measured outings and extrapolate across rig counts using weighted rig time.
    Exclude trial outings and return no estimate when the sample is empty.
    """
    work = getattr(summary, "rhino", None)
    if work is not None:
        # au travail (D217) : le débit d'une foreuse sur toutes tes sorties, tes foreuses à la dernière
        projected = tuple((count, round(work.per_rig * count, 1)) for count in range(1, rules.max_rigs + 1))
        return RigProjection(
            work.sorties, work.rigs, work.rate, work.per_rig, projected, at_work=True, setup_seconds=work.setup_seconds
        )
    per_rig = getattr(summary, "rig_tons_per_hour", None)
    rigs = getattr(summary, "rigs", None)
    seconds = int(getattr(summary, "vehicle_seconds", 0) or 0)
    tons = int(getattr(summary, "rig_tons", 0) or 0)
    if not per_rig or not rigs or seconds <= 0 or tons <= 0:
        return None
    rate = round(tons / (seconds / 3600.0), 1)
    projected = tuple((count, round(float(per_rig) * count, 1)) for count in range(1, rules.max_rigs + 1))
    return RigProjection(int(summary.vehicle_sessions), int(rigs), rate, float(per_rig), projected)


def rig_projection_text(projection: RigProjection) -> str:
    """Summarise sortie throughput and project yield across supported active rig counts."""
    label, detail = rig_projection_parts(projection)
    return prose.text(N_("{0} : {1}"), prose.native(label), prose.native(detail))


def rig_projection_parts(projection: RigProjection) -> tuple[str, str]:
    """Compose the projection's interface parts before joining them for terminal output."""
    where = (
        prose.plural_text(
            Nn_("tes {0} sorties mesurées", "tes {0} sorties mesurées"),
            prose.count_ref(0),
            prose.native(projection.sessions, ""),
        )
        if projection.sessions > 1
        else prose.text(N_("ta sortie mesurée"))
    )
    rigs = prose.rig_text(prose.native(projection.rigs), projection.rigs > 1)
    if projection.at_work:
        label = prose.text(N_("débit du Rhino au travail"))
        text = prose.text(
            N_("{0} t/h par foreuse sur {1}, {2} à la dernière ({3} t/h)"),
            prose.native(_num(projection.per_rig), ""),
            prose.native(where, ""),
            prose.native(rigs, ""),
            prose.native(_num(projection.tons_per_hour), ""),
        )
        if projection.setup_seconds:
            text = prose.add(
                text,
                prose.text(N_(", {0} d'installation par sortie"), prose.native(minutes(projection.setup_seconds), "")),
            )
    else:
        label = prose.text(N_("débit du Rhino"))
        text = prose.text(
            N_("{0} t/h sur {1}, ≈ {2} au rythme de tes récoltes ({3} t/h par foreuse)"),
            prose.native(_num(projection.tons_per_hour), ""),
            prose.native(where, ""),
            prose.native(rigs, ""),
            prose.native(_num(projection.per_rig), ""),
        )
    beyond = [(count, value) for count, value in projection.projected if count > projection.rigs]
    if beyond:
        first, rest = beyond[0], beyond[1:]
        parts = [
            prose.plural_text(
                Nn_("{0} foreuses ≈ {1} t/h", "{0} foreuses ≈ {1} t/h"),
                prose.count_ref(0),
                prose.native(first[0], ""),
                prose.native(_num(first[1]), ""),
            ),
            *(prose.text(N_("{0} ≈ {1}"), prose.native(count), prose.native(_num(value))) for count, value in rest),
        ]
        text = prose.add(text, prose.add(prose.text(N_(" ; extrapolé : ")), prose.join(", ", parts)))
        text = prose.add(text, prose.text(N_(", si chaque foreuse est relevée à temps et que les gisements suivent")))
    return label, text


# --- ce qu'une soute permet ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HoldPlan:
    """Ce qu'une soute partie pleine de drones peut raffiner, à `drones_per_ton` drones par tonne : sans synthèse, avec
    `syntheses` synthèses, et ce qu'il faudrait de synthèses (et de matériaux) pour la remplir. Les drones prennent la
    soute (une tonne chacun) : au-delà d'un drone par tonne, une soute pleine de drones ne se remplit pas de minerai."""

    capacity: int
    drones_per_ton: float
    start_drones: int
    syntheses: int
    tons_without_synthesis: float
    tons: float
    fill_syntheses: int
    fill_materials: dict[str, int]
    per_synthesis: int

    @property
    def full(self) -> bool:
        return self.tons >= self.capacity - 1e-9


def hold_plan(
    capacity: int, drones_per_ton: float, syntheses: int, drones: DroneRules, discount: float = 0.0
) -> HoldPlan:
    """La soute d'une boucle : pleine de drones au départ quand une tonne en demande plus d'un (sinon ce qu'il en faut,
    ⌈drones par tonne × soute⌉), chaque drone lancé laisse sa place au minerai, chaque synthèse en rend
    `per_synthesis`. Sans synthèse : soute ÷ drones par tonne ; avec : (soute + synthèses × rendu) ÷ drones par tonne,
    jamais plus que la soute ; la remplir demande ⌈(drones par tonne − 1) × soute ÷ rendu⌉ synthèses. `discount` : la
    part de matériaux économisée par synthèse avec un avantage d’escadron."""
    per = max(1, drones.per_synthesis)
    weight = max(1, drones.drone_tons)
    ratio = max(0.0, float(drones_per_ton))
    if ratio * weight <= 1.0 or capacity <= 0:
        start = math.ceil(ratio * capacity - 1e-9)
        return HoldPlan(capacity, ratio, start, 0, float(capacity), float(capacity), 0, {}, per)
    start = capacity // weight
    without = start / ratio
    planned = max(0, int(syntheses))
    tons = min(float(capacity), (start + planned * per) / ratio)
    fill = math.ceil((ratio * capacity - start) / per - 1e-9)
    materials = {
        name: math.ceil(count * fill * (1.0 - max(0.0, min(1.0, discount))) - 1e-9)
        for name, count in drones.synthesis_materials.items()
    }
    return HoldPlan(capacity, ratio, start, planned, round(without, 1), round(tons, 1), fill, materials, per)


def hold_text(plan: HoldPlan, *, why: str = "", measured_syntheses: str = "") -> str:
    """Describe limpet supply, synthesis and the hold's attainable refined tonnage, including material requirements
    when available.
    """
    rate = prose.add(
        prose.plural_text(
            Nn_("{0} drone par tonne raffinée", "{0} drone par tonne raffinée"),
            prose.count_ref(0),
            prose.native(_dec(plan.drones_per_ton, 2), ""),
        ),
        prose.text(N_(" ({0})"), prose.native(why, "")) if why else "",
    )
    if plan.drones_per_ton <= 1.0:
        enough = prose.plural_text(
            Nn_(
                "{0} drones suffisent pour la remplir sans synthèse",
                "{0} drones suffisent pour la remplir sans synthèse",
            ),
            prose.count_ref(0),
            prose.native(plan.start_drones, ""),
        )
        return prose.text(
            N_("soute de {0} t, à {1} : {2}"),
            prose.native(plan.capacity, ""),
            prose.native(rate, ""),
            prose.native(enough, ""),
        )
    text = prose.text(
        N_("soute de {0} t partie pleine de drones, à {1} : {2} t sans"),
        prose.native(plan.capacity, ""),
        prose.native(rate, ""),
        prose.native(_num(plan.tons_without_synthesis), ""),
    )
    text = prose.add(text, prose.text(N_(" synthèse")))
    if plan.syntheses:
        text = prose.add(
            text,
            prose.plural_text(
                Nn_(", {0} t avec {1} synthèse(s){2}", ", {0} t avec {1} synthèse(s){2}"),
                prose.count_ref(1),
                prose.native(_num(plan.tons), ""),
                prose.native(plan.syntheses, ""),
                prose.native(measured_syntheses, ""),
            ),
        )
    if plan.fill_syntheses > plan.syntheses:
        text = prose.add(
            text,
            prose.plural_text(
                Nn_(" ; {0} synthèses la rempliraient ({1})", " ; {0} synthèses la rempliraient ({1})"),
                prose.count_ref(0),
                prose.native(plan.fill_syntheses, ""),
                prose.native(materials_text(plan.fill_materials), ""),
            ),
        )
    return text


def materials_text(materials: Mapping[str, int]) -> str:
    """« Fer 280, Nickel 280 » : des matériaux de synthèse, dans les termes du jeu (`[material]` de game_terms.toml)."""
    return prose.join(
        ", ",
        (
            prose.text(N_("{0} {1}"), prose.native(prose.term("material", name), ""), prose.native(count, ""))
            for name, count in materials.items()
        ),
    )


# --- une boucle mesurée -------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Stop:
    """Un amarrage d'une boucle : la station, son système, sa durée (de l'amarrage au départ), ce qui s'y est fait."""

    station: str
    market_id: int | None
    system: int | None
    system_name: str
    docked_at: str
    seconds: float
    tons_sold: int = 0
    drones_bought: int = 0
    rearm: bool | None = None
    market: bool = False
    # son rôle dans la boucle : « before » (avant la fin du minage), « sale » (la vente principale), « extra » (une
    # vente en plus, nécessaire), « search » (recherche des prix), « drones » (achat de drones), « other » (autre)
    role: str = ""

    @property
    def kind(self) -> str:
        if self.tons_sold:
            return "sale"
        if self.drones_bought:
            return "drones"
        return "search" if self.market else "other"


@dataclass(frozen=True, slots=True)
class Reconnect:
    """Une reconnexion en pleine boucle de minage : quand, le temps perdu (du dernier événement de minage au premier
    qui suit), les collecteurs lancés juste avant (en vol, `[mining.drones] reconnect_flight_seconds`), et ce que la
    soute relue par le jeu dit du compte des drones (positif : plus de drones que le compte, négatif : des drones
    perdus ; None sans relevé)."""

    at: str
    seconds: float
    in_flight: int
    hold_gap: int | None


@dataclass(frozen=True, slots=True)
class Drones:
    """Le compte des drones d'une boucle, de la vente précédente à la première vente de celle-ci."""

    start: int | None
    bought: int
    sold: int
    syntheses: int
    synthesized: int
    materials: dict[str, int]
    prospectors: int
    collectors: int
    others: int
    ejected: int
    end: int | None
    gap: int  # ce que le jeu a relu en plus du compte (achats, synthèses, lancements, largages)

    @property
    def launched(self) -> int:
        return self.prospectors + self.collectors + self.others


@dataclass(frozen=True)
class AcquisitionTripSample:
    """One uninterrupted extraction-to-buyer journey, indexed within one run."""

    scope: str
    model: str
    tools: str | None
    vehicle: str | None
    site: str
    loadout: tuple[int, str] | None
    sold_tons: int
    seconds: float
    measured_return: bool


@dataclass(frozen=True)
class MiningLoop:
    """Une boucle de minage de tes journaux : des sessions, puis la vente de leur minerai."""

    started_at: str
    ended_at: str
    first_of_chain: bool
    source: int | None
    source_name: str
    rings: tuple[str, ...]
    target: int | None
    target_name: str
    origin: int | None  # le système d'où la boucle est partie (celui de la vente précédente) : le retour s'y mesure
    sessions: tuple[int, ...]
    tons: int
    refined: dict[str, int]
    sold_tons: int
    merits: int
    points: float
    effect: str | None
    capacity: int | None
    ship: str | None
    drones: Drones
    reconnects: tuple[Reconnect, ...]
    phases: dict[str, float]
    stops: tuple[Stop, ...]
    sale_stop: Stop | None
    broken: bool  # le jeu quitté entre le minage et la vente : trajet et vente non mesurés
    # le minerai raffiné puis largué, par marchandise ; une boucle au Rhino (ses sessions minées sont des sorties du
    # véhicule), l'instant où le vaisseau et le Rhino portaient ensemble ce que la soute du vaisseau peut prendre et le
    # temps miné au-delà, jusqu'au retour à bord : ce minerai-là est largué pour s'amarrer (D216)
    ejected: dict[str, int] = field(default_factory=dict)
    vehicle: bool = False
    hold_full_at: str | None = None
    over_seconds: float = 0.0
    direct_ring_sale: bool = False  # one extraction system; the next docking was the main sale
    acquisition_trip: AcquisitionTripSample | None = None
    truncated_phases: frozenset[str] = frozenset()

    @property
    def ejected_tons(self) -> int:
        return sum(self.ejected.values())

    @property
    def total_seconds(self) -> float:
        return sum(self.phases.values())

    @property
    def counted_seconds(self) -> float:
        return sum(value for key, value in self.phases.items() if key in COUNTED)

    @property
    def excluded_seconds(self) -> float:
        return sum(value for key, value in self.phases.items() if key not in COUNTED)

    @property
    def drones_per_ton(self) -> float | None:
        return round(self.drones.launched / self.tons, 3) if self.tons >= MIN_TONS and self.drones.launched else None

    @property
    def tons_per_hour(self) -> float | None:
        seconds = self.phases.get("mining", 0.0)
        return round(self.tons / (seconds / 3600.0), 1) if seconds >= 60 and self.tons else None

    @property
    def searched(self) -> int:
        """Les escales de recherche des prix d'après le minage : un marché consulté sans vendre, ou une vente que la
        station principale payait autant ; jamais les escales d'avant (chargement, mission, achat de drones)."""
        return sum(1 for stop in self.stops if stop.role == "search")

    @property
    def sale_stops(self) -> tuple[Stop, ...]:
        """Les escales de vente comptées : la principale et celles qui vendaient mieux qu'elle."""
        return tuple(stop for stop in self.stops if stop.role in SELLING)

    @property
    def markets(self) -> int:
        """Les marchés consultés après le minage : escales de vente comptées et de recherche des prix."""
        return self.searched + len(self.sale_stops)

    @property
    def rearm_station(self) -> str | None:
        """Une escale de vente qui a le réarmement : les drones s'y rachètent sans détour ; None sans elle."""
        return next((stop.station for stop in self.sale_stops if stop.rearm is True), None)

    @property
    def main_commodity(self) -> str | None:
        """La marchandise que la boucle a le plus raffinée : celle qu'elle visait."""
        if not self.refined:
            return None
        return max(self.refined.items(), key=lambda item: (item[1], item[0]))[0]

    def as_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "first_of_chain": self.first_of_chain,
            "source": self.source,
            "source_name": self.source_name,
            "rings": list(self.rings),
            "target": self.target,
            "target_name": self.target_name,
            "origin": self.origin,
            "sessions": list(self.sessions),
            "tons": self.tons,
            "refined": dict(self.refined),
            "sold_tons": self.sold_tons,
            "merits": self.merits,
            "points": round(self.points, 1),
            "effect": self.effect,
            "capacity": self.capacity,
            "ship": self.ship,
            "drones": {
                "start": self.drones.start,
                "bought": self.drones.bought,
                "sold": self.drones.sold,
                "syntheses": self.drones.syntheses,
                "synthesized": self.drones.synthesized,
                "materials": dict(self.drones.materials),
                "prospectors": self.drones.prospectors,
                "collectors": self.drones.collectors,
                "others": self.drones.others,
                "launched": self.drones.launched,
                "ejected": self.drones.ejected,
                "end": self.drones.end,
                "gap": self.drones.gap,
            },
            "drones_per_ton": self.drones_per_ton,
            "tons_per_hour": self.tons_per_hour,
            "reconnects": [
                {"at": r.at, "seconds": round(r.seconds), "in_flight": r.in_flight, "hold_gap": r.hold_gap}
                for r in self.reconnects
            ],
            "phases": {key: round(value) for key, value in self.phases.items() if value},
            "total_s": round(self.total_seconds),
            "counted_s": round(self.counted_seconds),
            "excluded_s": round(self.excluded_seconds),
            "stops": [
                {
                    "station": s.station,
                    "system": s.system_name,
                    "docked_at": s.docked_at,
                    "seconds": round(s.seconds),
                    "kind": s.kind,
                    "role": s.role,
                    "tons_sold": s.tons_sold,
                    "drones_bought": s.drones_bought,
                    "rearm": s.rearm,
                }
                for s in self.stops
            ],
            "sale_station": self.sale_stop.station if self.sale_stop else None,
            "sale_stations": [stop.station for stop in self.sale_stops],
            "sale_rearm": self.sale_stop.rearm if self.sale_stop else None,
            "rearm_station": self.rearm_station,
            "main_commodity": self.main_commodity,
            "searched": self.searched,
            "markets": self.markets,
            "broken": self.broken,
            "ejected": dict(self.ejected),
            "ejected_tons": self.ejected_tons,
            "vehicle": self.vehicle,
            "hold_full_at": self.hold_full_at,
            "over_s": round(self.over_seconds),
        }


# --- la mesure ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Event:
    at: datetime
    event: str
    row: sqlite3.Row


@dataclass(slots=True)
class _OpenStop:
    station: str
    market_id: int | None
    system: int | None
    system_name: str
    docked: datetime
    rearm: bool | None
    end: datetime | None = None
    drones_bought: int = 0
    market: bool = False
    last_deal: datetime | None = None  # la dernière vente ou le dernier achat de drones de l'escale
    foot: float = 0.0  # secondes passées à pied à quai pendant l'escale (`Disembark` puis `Embark`), bornées à elle
    foot_since: datetime | None = None
    walks: list[tuple[datetime, datetime]] = field(default_factory=list)


_sheet_history: ContextVar[tuple[sqlite3.Connection, JournalHistory] | None] = ContextVar("sheet_history", default=None)


class JournalHistory:
    """Reuse one immutable journal input across system sheets belonging to this engine."""

    max_bytes = 64 * 1024 * 1024

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._revision: bytes | None = None
        self._events: tuple[_Event, ...] | None = None

    @contextmanager
    def using(self, reader: sqlite3.Connection) -> Iterator[None]:
        """Bind only the sheet's own read connection for the duration of its call."""
        token = _sheet_history.set((reader, self))
        try:
            yield
        finally:
            _sheet_history.reset(token)

    def read(self, conn: sqlite3.Connection) -> Sequence[_Event]:
        # The revision and the rows must come from the very same SQLite snapshot.
        if not conn.in_transaction or conn.execute("PRAGMA user_version").fetchone()[0] < 65:
            return _read_events(conn)
        row = conn.execute("SELECT token FROM journal_event_revision WHERE id=1").fetchone()
        if row is None:
            return _read_events(conn)
        revision = row[0]
        with self._lock:
            known = self._revision == revision
            cached = self._events
        if known and cached is not None:
            return cached
        events = _read_events(conn)
        if known:  # Already measured and too large to keep.
            return events
        items = tuple(events)
        size = sys.getsizeof(items)
        for item in items:
            size += sys.getsizeof(item) + sys.getsizeof(item.at) + sys.getsizeof(item.row)
            size += sys.getsizeof(tuple(item.row)) + sum(map(sys.getsizeof, item.row))
            if size > self.max_bytes:
                break
        with self._lock:
            self._revision = revision
            self._events = items if size <= self.max_bytes else None
        return items


def _read_events(conn: sqlite3.Connection) -> list[_Event]:
    out: list[_Event] = []
    for row in repo.mining_loop_events(conn):
        try:
            moment = parse_timestamp(str(row["timestamp"]))
        except (ValueError, TypeError):
            continue
        out.append(_Event(moment, str(row["event"]), row))
    return out


def _stops(events: Sequence[_Event], drones: DroneRules, after_deal: float = 120.0) -> list[_OpenStop]:
    """Read chronological docking intervals through undocking or jumping away. If a session ends while docked, cap
    a trading stop at the configured interval after the last sale or limpet purchase. End a stop with no
    transaction at the session boundary. Track time spent on foot inside each interval separately.
    """
    stops: list[_OpenStop] = []
    current: _OpenStop | None = None

    def close(stop: _OpenStop, at: datetime) -> None:
        """Close the docking interval at the requested time. Include only the part of an on-foot interval that
        falls within the retained docking period, including when a session ends on foot.
        """
        stop.end = at
        if stop.foot_since is not None:
            stop.walks.append((stop.foot_since, at))
            stop.foot_since = None
        stop.foot = sum(
            max(0.0, (min(until, at) - max(since, stop.docked)).total_seconds()) for since, until in stop.walks
        )

    for item in events:
        row, event = item.row, item.event
        if event == "Docked" or (event == "Location" and row["docked"] in (1, True)):
            if current is not None and current.end is None:
                close(current, item.at)
            current = _OpenStop(
                station=str(row["station_name"] or "?"),
                market_id=_int(row["market_id"]),
                system=_int(row["system_address"]),
                system_name=str(row["star_system"] or "?"),
                docked=item.at,
                rearm=drones.sells_drones(row["services"]) if event == "Docked" else None,
            )
            stops.append(current)
        elif current is not None and current.end is None:
            if event in ("Undocked", "FSDJump", "CarrierJump"):
                close(current, item.at)
            elif event in ("LoadGame", "Shutdown", "Died"):
                deal = current.last_deal
                close(current, item.at if deal is None else min(item.at, deal + timedelta(seconds=after_deal)))
            elif event == "Disembark" and row["on_station"] in (1, True):
                current.foot_since = item.at
            elif event == "Embark" and current.foot_since is not None:
                current.walks.append((current.foot_since, item.at))
                current.foot_since = None
            elif event == "BuyDrones":
                current.drones_bought += _int(row["count"]) or 0
                current.last_deal = item.at
            elif event in ("MarketSell", "SellDrones"):
                current.last_deal = item.at
            elif event == "Market":
                current.market = True
    if current is not None and current.end is None and events:
        close(current, events[-1].at)
    return stops


class _Hold:
    """Le compte des drones de la soute, événement par événement : None tant qu'aucun relevé ne le fonde, recalé sur
    chaque inventaire relu par le jeu (l'écart est gardé), vide quand la soute l'est. Les drones passés au
    porte-vaisseaux ou repris (`CargoTransfer`) s'y comptent ; un compte qui passerait sous zéro dit que le jeu avait
    plus de drones que le compte : l'écart est gardé et le compte repart de zéro."""

    def __init__(self, events: Sequence[_Event], drones: DroneRules) -> None:
        self.times: list[datetime] = []
        self.values: list[int | None] = []
        # (instant, relu, attendu) de chaque relevé d'inventaire quand le compte était connu
        self.readings: list[tuple[datetime, int, int]] = []
        count: int | None = None
        ship: int | None = None
        for item in events:
            row, event = item.row, item.event
            if event == "Cargo":
                if row["inventory"] == "array":
                    read = int(row["hold_drones"] or 0)
                    if count is not None:
                        self.readings.append((item.at, read, count))
                    count = read
                elif _int(row["count"]) == 0:
                    if count is not None and count != 0:
                        self.readings.append((item.at, 0, count))
                    count = 0
            elif event == "BuyDrones" and count is not None:
                count += _int(row["count"]) or 0
            elif event == "SellDrones" and count is not None:
                count -= _int(row["count"]) or 0
            elif event == "Synthesis" and count is not None:
                count += int(drones.synthesis_yield.get(str(row["name"] or ""), 0))
            elif event == "LaunchDrone" and count is not None:
                count -= 1
            elif event == "EjectCargo" and str(row["type"] or "").lower() == "drones" and count is not None:
                count -= _int(row["count"]) or 0
            elif event == "CargoTransfer" and count is not None:
                # A transfer larger than the remaining cargo can duplicate a previous carrier transfer.
                count = max(0, count + int(row["drones_moved"] or 0))
            elif event == "Died":
                count = None
            elif event in ("Loadout", "LoadGame"):
                hull = _int(row["ship_id"])
                if hull is not None and ship is not None and hull != ship:
                    count = None  # un autre vaisseau : sa soute n'est pas celle-ci
                if hull is not None:
                    ship = hull
            if count is not None and count < 0:
                self.readings.append((item.at, 0, count))
                count = 0
            self.times.append(item.at)
            self.values.append(count)

    def at(self, moment: datetime) -> int | None:
        """Le compte après le dernier événement à `moment` ou avant."""
        index = bisect.bisect_right(self.times, moment) - 1
        return self.values[index] if index >= 0 else None

    def gaps(self, start: datetime, end: datetime) -> list[tuple[datetime, int]]:
        return [(at, read - expected) for at, read, expected in self.readings if start < at <= end]


def _first(events: Sequence[_Event], times: Sequence[datetime], start: datetime, end: datetime, test: Any) -> Any:
    index = bisect.bisect_right(times, start)
    while index < len(events) and events[index].at <= end:
        if test(events[index]):
            return events[index]
        index += 1
    return None


def _count(events: Sequence[_Event], times: Sequence[datetime], start: datetime, end: datetime, test: Any) -> int:
    """Somme de `test(événement)` sur ]start ; end]."""
    index = bisect.bisect_right(times, start)
    total = 0
    while index < len(events) and events[index].at <= end:
        total += int(test(events[index]) or 0)
        index += 1
    return total


def _ring_exit(item: _Event) -> bool:
    return item.event == "SupercruiseExit" and str(item.row["body_type"] or "") == "PlanetaryRing"


def _reload(item: _Event) -> bool:
    return item.event == "LoadGame"


def _quit(item: _Event) -> bool:
    return item.event in ("LoadGame", "Shutdown", "Died")


@dataclass(slots=True)
class _Group:
    sessions: list[sqlite3.Row]
    sales: list[sqlite3.Row]


def _mined(session: Mapping[str, Any] | sqlite3.Row) -> bool:
    """Treat one minute of mining or prospecting as a session. Dockside refinery residue cannot start a loop."""
    return int(session["duration_s"] or 0) >= 60 or int(session["prospected"] or 0) > 0


def _groups(sessions: Sequence[sqlite3.Row], sales: Sequence[sqlite3.Row]) -> list[_Group]:
    """Tes sessions groupées jusqu'à la vente de leur minerai : une boucle se ferme sur les ventes qui suivent sa
    dernière session minée, avant la suivante ; un reliquat de raffinerie (`_mined`) rejoint la boucle en cours."""
    times = [parse_timestamp(str(s["sold_at"])) for s in sales]
    mined = [index for index, session in enumerate(sessions) if _mined(session)]
    groups: list[_Group] = []
    pending: list[sqlite3.Row] = []
    cursor = 0
    for rank, index in enumerate(mined):
        # les reliquats d'avant cette session minée appartiennent à la boucle en cours
        pending.extend(sessions[cursor : index + 1])
        cursor = index + 1
        end = parse_timestamp(str(sessions[index]["ended_at"]))
        following = parse_timestamp(str(sessions[mined[rank + 1]]["started_at"])) if rank + 1 < len(mined) else None
        limit = end + SALE_WINDOW if following is None else min(following, end + SALE_WINDOW)
        low = bisect.bisect_right(times, end)
        high = bisect.bisect_left(times, limit)
        if high > low:
            # les reliquats raffinés avant la dernière vente de la série en sont aussi
            last = times[high - 1]
            while cursor < len(sessions) and not _mined(sessions[cursor]):
                if parse_timestamp(str(sessions[cursor]["started_at"])) > last:
                    break
                pending.append(sessions[cursor])
                cursor += 1
            groups.append(_Group(list(pending), list(sales[low:high])))
            pending = []
    return groups


def measure(conn: sqlite3.Connection, rules: GameRules) -> MiningLoopMeasures:
    """Tes boucles de minage, lues une fois par table (`loops.measure`, appelé par `score.calibrate`), et ce que tes
    sessions disent des drones par tonne, système par système."""
    sessions = repo.mining_loop_sessions(conn)
    site, ratios = _site_drones(sessions)
    idle = rules.verification.mining_idle_minutes * 60.0
    if not sessions:
        return MiningLoopMeasures(
            site_drones=site,
            session_ratios=ratios,
            idle_seconds=idle,
            extraction_history=mining_attribution.measured_history(conn, sessions, rules),
        )
    sales = repo.mined_sales(conn)
    scope = _sheet_history.get()
    events = scope[1].read(conn) if scope is not None and scope[0] is conn else _read_events(conn)
    history = mining_attribution.measured_history(conn, sessions, rules, hold_events=(item.row for item in events))
    times = [item.at for item in events]
    drones = rules.drones
    stops = _stops(events, drones, rules.verification.stop_after_deal_seconds)
    hold = _Hold(events, drones)
    squadron = repo.squadron_state(conn)
    loops: list[MiningLoop] = []
    previous: tuple[datetime, datetime, int | None, int | None] | None = None

    def price(market: int, commodity: str, since: datetime, until: datetime) -> int | None:
        return repo.market_price_between(conn, market, commodity, iso_utc(since), iso_utc(until))

    for group in _groups(sessions, sales):
        loop = _loop(group, previous, events, times, stops, hold, rules, squadron, price)
        if loop is None:
            continue
        loops.append(loop)
        previous = (
            parse_timestamp(loop.ended_at),
            parse_timestamp(str(group.sales[-1]["sold_at"])),
            loop.target,
            _int(group.sales[-1]["market_id"]),
        )
    laser_site, laser_ratios = _site_drones([row for row in sessions if row["session_id"] in history.laser.session_ids])
    laser_resources = MiningLoopMeasures(
        loops=tuple(loop for loop in loops if loop.sessions and history.laser.session_ids.issuperset(loop.sessions)),
        site_drones=laser_site,
        session_ratios=laser_ratios,
        idle_seconds=idle,
    )
    return MiningLoopMeasures(
        loops=tuple(loops),
        site_drones=site,
        session_ratios=ratios,
        idle_seconds=idle,
        extraction_history=history,
        laser_resources=laser_resources,
    )


def _site_drones(sessions: Sequence[sqlite3.Row]) -> tuple[dict[int, tuple[int, int, int]], tuple[float, ...]]:
    """Drones lancés, tonnes et sessions par système ; drones par tonne de chaque session d'au moins `MIN_TONS`."""
    site: dict[int, list[int]] = {}
    ratios: list[float] = []
    for row in sessions:
        if "vehicle" in row.keys() and row["vehicle"]:
            continue  # le Rhino mine au sol sans drone : ses tonnes ne diluent pas les drones de tes anneaux
        tons = int(row["tons"] or 0)
        launched = int(row["prospectors"] or 0) + int(row["collectors"] or 0)
        address = _int(row["system_address"])
        if address is not None and tons > 0:
            entry = site.setdefault(address, [0, 0, 0])
            entry[0] += launched
            entry[1] += tons
            entry[2] += 1
        if tons >= MIN_TONS and launched:
            ratios.append(launched / tons)
    return {address: (e[0], e[1], e[2]) for address, e in site.items()}, tuple(ratios)


def _direct_ring_sale(
    timed: Sequence[sqlite3.Row],
    source: int | None,
    after: Sequence[int],
    main: int | None,
) -> bool:
    """Whether the actual extraction sessions led straight to one local buyer."""
    return bool(
        after
        and after[0] == main
        and source is not None
        and all(not _column(session, "vehicle") and _int(session["system_address"]) == source for session in timed)
    )


def _acquisition_trip(
    sessions: Sequence[sqlite3.Row],
    events: Sequence[_Event],
    times: Sequence[datetime],
    start: datetime,
    first_start: datetime,
    end: datetime,
    source: int | None,
    previous_market: int | None,
    after: Sequence[int],
    sale: Stop | None,
    stops: Sequence[Stop],
    phases: Mapping[str, float],
    truncated: set[str],
) -> AcquisitionTripSample | None:
    """Attribute only an uninterrupted journey from one extraction site straight to one buyer."""
    if truncated.intersection(("transit", "sale")):
        return None
    if sale is None or not sale.market_id or len(after) != 1 or stops[after[0]] != sale or phases["transit"] <= 0:
        return None
    fits = {(row["ship"], _column(row, "tools"), _column(row, "vehicle"), row["body_name"]) for row in sessions}
    if len(fits) != 1 or any(_int(row["system_address"]) != source for row in sessions):
        return None
    model, tools, vehicle, site = fits.pop()
    if not model or not site or not (tools or vehicle):
        return None

    def outfit_boundary(event: _Event) -> bool:
        return event.event in ("Loadout", "ShipyardSwap", "ShipyardNew", "NewCommander", "ClearSavedGame") or _quit(
            event
        )

    # A later loadout, switch or relog during the run breaks attribution. A
    # journal reference is compared only inside the same admitted read snapshot.
    if _first(events, times, first_start, end, lambda e: outfit_boundary(e) or e.event == "GameModeChange") is not None:
        return None
    active = _last(events, times, times[0], first_start, outfit_boundary) if times else None
    if active is None or active.event != "Loadout" or str(active.row["ship"]).lower() != model.lower():
        return None
    mode = _last(events, times, times[0], first_start, lambda e: e.event in ("GameModeChange", "LoadGame"))
    if (
        mode is None
        or mode.event != "GameModeChange"
        or mode.row["game_mode"] != "MainGame"
        or active.at < mode.at
        or not active.row["commander_scope"]
        or active.row["file_id"] != mode.row["file_id"]
    ):
        return None
    scope = str(active.row["commander_scope"])
    loadout = (int(active.row["event_id"]), str(active.row["timestamp"]))
    back = 0.0
    if (
        previous_market == sale.market_id
        and phases["return"] > 0
        and "return" not in truncated
        and active.at < start
        and not any(parse_timestamp(stop.docked_at) < first_start for stop in stops)
    ):
        back = phases["return"]
    transit = phases["transit"]
    return AcquisitionTripSample(
        scope,
        model.lower(),
        tools,
        vehicle,
        site,
        loadout,
        sale.tons_sold,
        transit + phases["sale"] + (back or transit),
        bool(back),
    )


def _loop(
    group: _Group,
    previous: tuple[datetime, datetime, int | None, int | None] | None,
    events: Sequence[_Event],
    times: Sequence[datetime],
    stops: Sequence[_OpenStop],
    hold: _Hold,
    rules: GameRules,
    squadron: Mapping[str, str],
    price: Any = None,
) -> MiningLoop | None:
    """Une boucle : ses sessions, ses escales et leur rôle, son temps, ses drones, ses mérites. `price(marché,
    marchandise, depuis, jusqu'à)` : le prix qu'un marché payait pendant la boucle (`repo.market_price_between`), de
    quoi dire si une seconde escale de vente vendait mieux que la principale ; sans lui, elle compte comme vente."""
    sessions = group.sessions
    first_start = min(parse_timestamp(str(s["started_at"])) for s in sessions if _mined(s))
    # la fin du minage : la dernière session minée ; le reliquat que la raffinerie rend ensuite n'en est pas
    timed = [s for s in sessions if _mined(s)] or list(sessions)
    mining_end = max(parse_timestamp(str(s["ended_at"])) for s in timed)
    first_sale = parse_timestamp(str(group.sales[0]["sold_at"]))
    last_sale = parse_timestamp(str(group.sales[-1]["sold_at"]))
    # le départ : la fin de la boucle précédente, sans chargement du jeu entre les deux ; sinon le début de la partie
    first_of_chain = True
    origin: int | None = None
    start = first_start
    ledger_start = first_start
    if previous is not None and previous[0] <= first_start:
        if _first(events, times, previous[0], first_start, _quit) is None:
            start, ledger_start, origin, first_of_chain = previous[0], previous[1], previous[2], False
    if first_of_chain:
        lower = previous[0] if previous is not None and previous[0] <= first_start else first_start - SALE_WINDOW
        loaded = _last(events, times, lower, first_start, _reload)
        if loaded is not None:
            position = _first(
                events, times, loaded.at, loaded.at + timedelta(minutes=3), lambda e: e.event == "Location"
            )
            start = position.at if position is not None else loaded.at
            ledger_start = start
            # le compte des drones repart de la soute que le jeu relit au chargement : ce qui précède appartient à une
            # autre partie
            reading = _first(
                events, times, loaded.at, min(first_start, loaded.at + timedelta(minutes=3)),
                lambda e: e.event == "Cargo" and (e.row["inventory"] == "array" or _int(e.row["count"]) == 0),
            )  # fmt: skip
            if reading is not None:
                ledger_start = max(ledger_start, reading.at)
    heaviest = max(sessions, key=lambda s: int(s["tons"] or 0))
    source_address = _int(heaviest["system_address"])
    # les amarrages de la boucle
    inside = [s for s in stops if start <= s.docked <= last_sale + timedelta(seconds=1)]
    sold_at_stop: dict[int, list[Any]] = {}
    for sale in group.sales:
        moment = parse_timestamp(str(sale["sold_at"]))
        for index, stop in enumerate(inside):
            if stop.docked <= moment <= (stop.end or moment) and (
                stop.market_id is None or _int(sale["market_id"]) in (None, stop.market_id)
            ):
                sold_at_stop.setdefault(index, []).append(sale)
                break
    tons_at = {index: sum(int(s["tons"] or 0) for s in found) for index, found in sold_at_stop.items()}
    selling = sorted(index for index, tons in tons_at.items() if tons)
    main_index = max(selling, key=lambda i: (tons_at[i], -i)) if selling else None
    last_index = selling[-1] if selling else None
    end = (inside[last_index].end or last_sale) if last_index is not None else last_sale
    end = max(end, last_sale)
    roles = _roles(inside, sold_at_stop, main_index, mining_end, start, end, price)
    finished: list[Stop] = []
    for index, stop in enumerate(inside):
        finish = stop.end or stop.docked
        finished.append(
            Stop(
                station=stop.station,
                market_id=stop.market_id,
                system=stop.system,
                system_name=stop.system_name,
                docked_at=iso_utc(stop.docked),
                # le temps à pied à quai n'est pas celui de l'escale (`_stops`)
                seconds=max(0.0, (finish - stop.docked).total_seconds() - stop.foot),
                tons_sold=tons_at.get(index, 0),
                drones_bought=stop.drones_bought,
                rearm=stop.rearm,
                market=stop.market,
                role=roles[index],
            )
        )
    phases = dict.fromkeys(PHASES, 0.0)
    truncated: set[str] = set()
    idle = timedelta(minutes=rules.verification.mining_idle_minutes)
    limit = idle.total_seconds()
    # avant le minage : le détour aux drones, puis le retour à l'anneau (ou le début de partie)
    restock_spans: list[tuple[datetime, datetime]] = []
    for index, stop in enumerate(inside):
        if stop.docked >= first_start or finished[index].kind != "drones":
            continue
        if stop.system is not None and source_address is not None and stop.system != source_address:
            # At a rearm stop on the way back to the ring, count only the purchase as rearm time. The travel already
            # belongs to the return or the start of the session.
            restock_spans.append((stop.docked, stop.end or stop.docked))
            continue
        anchor = start
        exit_before = _last(events, times, start, stop.docked, _ring_exit)
        if exit_before is not None:
            anchor = exit_before.at
        leave = _first(events, times, anchor, stop.docked, lambda e: e.event == "SupercruiseEntry")
        begin = max(start, leave.at if leave is not None else anchor)
        back = _first(events, times, stop.end or stop.docked, first_start, _ring_exit)
        finish = min(first_start, back.at if back is not None else first_start)
        if finish > begin and (finish - begin) <= idle:
            restock_spans.append((begin, finish))
    restock_before = _union(restock_spans)
    before = max(0.0, (first_start - start).total_seconds())
    phases["restock"] += min(before, restock_before)
    # le temps à pied à quai des escales d'avant le minage n'est pas le détour aux drones
    walked = sum(stop.foot for stop in inside if stop.docked < first_start)
    moved = min(walked, phases["restock"])
    phases["restock"] -= moved
    phases["foot"] += moved
    rest = max(0.0, before - restock_before)
    # plus long qu'une pause de minage : autre chose qu'un retour à l'anneau (une partie entière, une autre activité)
    approach_phase = "start" if first_of_chain else "return"
    if rest > limit:
        truncated.add(approach_phase)
    phases[approach_phase] += min(rest, limit)
    phases["other"] += max(0.0, rest - limit)
    # le minage, et ce qui sépare deux sessions
    reconnects: list[Reconnect] = []
    flight = timedelta(seconds=rules.drones.reconnect_flight_seconds)
    ordered = sorted(timed, key=lambda s: str(s["started_at"]))
    phases["mining"] = float(sum(int(s["duration_s"] or 0) for s in sessions))
    for prev, nxt in zip(ordered, ordered[1:], strict=False):
        gap_start = parse_timestamp(str(prev["ended_at"]))
        gap_end = parse_timestamp(str(nxt["started_at"]))
        gap = (gap_end - gap_start).total_seconds()
        if gap <= 0:
            continue
        reload = _first(events, times, gap_start, gap_end, _reload)
        if reload is not None and gap <= limit:
            phases["reconnect"] += gap
            in_flight = _count(
                events,
                times,
                reload.at - flight,
                reload.at,
                lambda e: e.event == "LaunchDrone" and str(e.row["type"] or "") == "Collection",
            )
            read = next((g for at, g in hold.gaps(reload.at, reload.at + timedelta(minutes=2))), None)
            reconnects.append(Reconnect(iso_utc(reload.at), gap, in_flight, read))
        elif gap <= limit and any(gap_start <= s.docked <= gap_end and s.drones_bought for s in inside):
            phases["restock"] += gap
        elif reload is None and gap <= limit:
            phases["between"] += gap
        else:
            phases["other"] += gap
    # après le minage : jusqu'au premier amarrage, puis chaque escale et le trajet qui y mène, selon son rôle ; les
    # escales de vente et les trajets entre elles font la vente, la recherche des prix emporte le trajet qui en part
    after = [index for index, stop in enumerate(inside) if stop.docked >= mining_end]
    broken = _first(events, times, mining_end, end - timedelta(seconds=1), _quit) is not None
    if after:
        first_dock = inside[after[0]].docked
        pieces: list[tuple[str, float]] = [("transit", max(0.0, (first_dock - mining_end).total_seconds()))]
        previous_role: str | None = None
        previous_end: datetime | None = None
        for index in after:
            stop, role = inside[index], roles[index]
            if previous_end is not None and previous_role is not None:
                hop = max(0.0, (stop.docked - previous_end).total_seconds())
                if role in SELLING:
                    joined = previous_role in SELLING or previous_role == "drones"
                    phase = "sale" if joined else ROLE_PHASES[previous_role]
                else:
                    phase = ROLE_PHASES[role]
                pieces.append((phase, hop))
            pieces.append((ROLE_PHASES[role], finished[index].seconds))
            if stop.foot:
                pieces.append(("foot", stop.foot))
            previous_role, previous_end = role, stop.end or stop.docked
            if index == last_index:
                break  # la boucle finit à sa dernière vente
        # au-delà d'une pause de minage, un trajet ou une escale n'en est plus un : le reste est une pause
        for phase, value in pieces:
            if value > limit:
                truncated.add(phase)
            phases[phase] += min(value, limit)
            phases["other"] += max(0.0, value - limit)
    else:
        phases["transit"] = max(0.0, (first_sale - mining_end).total_seconds())
        phases["sale"] = max(0.0, (end - first_sale).total_seconds())
    if broken:
        # le jeu quitté entre le minage et la vente : ce temps n'est pas celui d'une boucle
        phases["other"] += phases["transit"] + phases["search"]
        phases["transit"] = phases["search"] = 0.0
    # les drones, de la vente précédente à la première vente de celle-ci
    ledger = _ledger(events, times, hold, ledger_start, first_sale, rules.drones, first_of_chain)
    # minerai et mérites
    refined: dict[str, int] = {}
    for session in sessions:
        for commodity, tons in _refined(session["refined"]).items():
            refined[commodity] = refined.get(commodity, 0) + tons
    tons = sum(int(s["tons"] or 0) for s in sessions)
    rings = tuple(dict.fromkeys(str(s["body_name"]) for s in sessions if s["body_name"]))
    merits = 0
    points = 0.0
    effect: str | None = None
    for sale in group.sales:
        gained = int(sale["merits"] or 0)
        merits += gained
        effect = effect or (str(sale["pp_activity"]) if sale["pp_activity"] else None)
        if gained and sale["pp_activity"]:
            advantage = rules.merit_advantage(
                squadron, str(sale["sold_at"]), system_faction=sale["controlling_faction"]
            )
            base = float(merits_before_advantage(gained, advantage))
            points += base / rules.merits_per_cp(str(sale["pp_activity"]))
    sale_stop = finished[main_index] if main_index is not None else None
    target_sale = group.sales[0]
    capacity = _capacity(events, times, mining_end)
    # le minerai largué, et pour une boucle au Rhino le temps miné une fois le vaisseau plein avec lui
    ejected: dict[str, int] = {}
    for session in sessions:
        for commodity, count in _refined(_column(session, "ejected")).items():
            ejected[commodity] = ejected.get(commodity, 0) + count
    vehicle = all(_column(s, "vehicle") for s in timed)
    full_at: datetime | None = None
    over = 0.0
    for session in timed:
        stamp = _column(session, "hold_full_at")
        if not _column(session, "vehicle") or not stamp:
            continue
        moment = parse_timestamp(str(stamp))
        full_at = moment if full_at is None else min(full_at, moment)
        over += max(0.0, (parse_timestamp(str(session["ended_at"])) - moment).total_seconds())
    return MiningLoop(
        started_at=iso_utc(start),
        ended_at=iso_utc(end),
        first_of_chain=first_of_chain,
        source=source_address,
        source_name=str(heaviest["star_system"] or "?"),
        rings=rings,
        target=sale_stop.system if sale_stop is not None else _int(target_sale["system_address"]),
        target_name=sale_stop.system_name if sale_stop is not None else str(target_sale["star_system"] or "?"),
        origin=origin,
        sessions=tuple(int(s["session_id"]) for s in sessions),
        tons=tons,
        refined=refined,
        sold_tons=sum(int(s["tons"] or 0) for s in group.sales),
        merits=merits,
        points=points,
        effect=effect,
        capacity=capacity,
        ship=str(heaviest["ship"]) if heaviest["ship"] else None,
        drones=ledger,
        reconnects=tuple(reconnects),
        phases={key: round(value, 1) for key, value in phases.items()},
        stops=tuple(finished),
        sale_stop=sale_stop,
        broken=broken,
        ejected=ejected,
        vehicle=vehicle,
        hold_full_at=iso_utc(full_at) if full_at is not None else None,
        over_seconds=round(over, 1),
        direct_ring_sale=_direct_ring_sale(timed, source_address, after, main_index),
        acquisition_trip=_acquisition_trip(
            timed,
            events,
            times,
            start,
            first_start,
            last_sale,
            source_address,
            previous[3] if previous and not first_of_chain else None,
            after,
            sale_stop,
            finished,
            phases,
            truncated,
        )
        if not broken
        else None,
        truncated_phases=frozenset(truncated),
    )


def _column(row: Mapping[str, Any] | sqlite3.Row, name: str) -> Any:
    """La valeur d'une colonne de session, None quand la ligne ne la porte pas (une ligne d'avant le schéma 44)."""
    return row[name] if name in row.keys() else None


def _roles(
    inside: Sequence[_OpenStop],
    sold: Mapping[int, Sequence[Any]],
    main: int | None,
    mining_end: datetime,
    start: datetime,
    end: datetime,
    price: Any,
) -> dict[int, str]:
    """Le rôle de chaque escale de la boucle (`Stop.role`). Après le minage : la vente principale ; une autre escale
    qui vend est une vente en plus quand la principale payait moins ce qu'elle y a vendu, ou ne l'achetait pas, et de
    la recherche des prix quand la principale le payait autant ou mieux (son ordre relevé pendant la boucle) ; sans
    relevé de la principale, elle compte comme vente : rien ne prouve qu'elle était de trop. Une escale sans vente est
    un achat de drones, sinon de la recherche des prix (un marché consulté), sinon autre chose (une mission)."""
    window = start - SALE_WINDOW
    main_market = inside[main].market_id if main is not None else None

    def matched(sale: Any) -> bool:
        if main_market is None or price is None or sale["sell_price"] is None:
            return False
        paid = price(main_market, str(sale["commodity"]), window, end)
        return paid is not None and paid >= int(sale["sell_price"])

    roles: dict[int, str] = {}
    for index, stop in enumerate(inside):
        found = sold.get(index) or []
        if stop.docked < mining_end:
            roles[index] = "drones" if stop.drones_bought and not found else "before"
        elif index == main:
            roles[index] = "sale"
        elif found:
            roles[index] = "search" if all(matched(sale) for sale in found) else "extra"
        elif stop.drones_bought:
            roles[index] = "drones"
        else:
            roles[index] = "search" if stop.market else "other"
    return roles


def _refined(text: Any) -> dict[str, int]:
    try:
        data = json.loads(text) if isinstance(text, str) else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): int(v) for k, v in data.items() if isinstance(v, int) and not isinstance(v, bool)}


def _last(events: Sequence[_Event], times: Sequence[datetime], start: datetime, end: datetime, test: Any) -> Any:
    index = bisect.bisect_left(times, end) - 1
    while index >= 0 and events[index].at >= start:
        if test(events[index]):
            return events[index]
        index -= 1
    return None


def _union(spans: Iterable[tuple[datetime, datetime]]) -> float:
    total = 0.0
    current: tuple[datetime, datetime] | None = None
    for begin, finish in sorted(spans):
        if current is None or begin > current[1]:
            if current is not None:
                total += (current[1] - current[0]).total_seconds()
            current = (begin, finish)
        else:
            current = (current[0], max(current[1], finish))
    if current is not None:
        total += (current[1] - current[0]).total_seconds()
    return total


def _capacity(events: Sequence[_Event], times: Sequence[datetime], moment: datetime) -> int | None:
    """La soute du vaisseau qui minait : le dernier `Loadout` d'avant la fin du minage."""
    found = _last(events, times, moment - timedelta(days=30), moment, lambda e: e.event == "Loadout")
    return _int(found.row["capacity"]) if found is not None else None


def _ledger(
    events: Sequence[_Event],
    times: Sequence[datetime],
    hold: _Hold,
    start: datetime,
    first_sale: datetime,
    drones: DroneRules,
    first_of_chain: bool,
) -> Drones:
    """Les drones de ]start ; première vente[ : achats, reventes, synthèses, lancements par type, largages, la soute au
    départ et à l'arrivée, et l'écart entre ce compte et la soute relue par le jeu."""
    end = first_sale - timedelta(microseconds=1)
    bought = sold = syntheses = synthesized = prospectors = collectors = others = ejected = 0
    index = bisect.bisect_right(times, start)
    while index < len(events) and events[index].at <= end:
        item = events[index]
        row = item.row
        if item.event == "BuyDrones":
            bought += _int(row["count"]) or 0
        elif item.event == "SellDrones":
            sold += _int(row["count"]) or 0
        elif item.event == "Synthesis":
            made = int(drones.synthesis_yield.get(str(row["name"] or ""), 0))
            if made:
                syntheses += 1
                synthesized += made
        elif item.event == "LaunchDrone":
            kind = str(row["type"] or "")
            if kind == "Prospector":
                prospectors += 1
            elif kind == "Collection":
                collectors += 1
            else:
                others += 1
        elif item.event == "EjectCargo" and str(row["type"] or "").lower() == "drones":
            ejected += _int(row["count"]) or 0
        index += 1
    materials = {name: count * syntheses for name, count in drones.synthesis_materials.items()} if syntheses else {}
    initial = hold.at(start)
    final = hold.at(end)
    gap = sum(value for _at, value in hold.gaps(start, end))
    if final is not None and final < 0:
        gap -= final  # une soute ne compte pas de drones en négatif : le jeu en avait au moins autant de plus
        final = 0
    return Drones(
        start=initial,
        bought=bought,
        sold=sold,
        syntheses=syntheses,
        synthesized=synthesized,
        materials=materials,
        prospectors=prospectors,
        collectors=collectors,
        others=others,
        ejected=ejected,
        end=final,
        gap=gap,
    )


# --- ce que l'estimation en retient -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Legs:
    """Le trajet mesuré d'un appui à une cible : jusqu'au premier amarrage d'après le minage, la vente (ses escales et
    les trajets entre elles), le retour (mesuré, sinon None), sur combien de boucles (de la marchandise visée quand
    `commodity` est dite), et la recherche des prix qu'elles ont exclue (`markets` : les marchés consultés)."""

    transit: float
    back: float | None
    sale: float
    loops: int
    returns: int
    search: float
    markets: int
    sale_station: str | None
    sale_stops: int = 1
    commodity: str | None = None


@dataclass(frozen=True)
class MiningLoopMeasures:
    """Tes boucles de minage et tes drones par tonne, mesurés une fois par table."""

    loops: tuple[MiningLoop, ...] = ()
    # système -> (drones lancés, tonnes, sessions)
    site_drones: dict[int, tuple[int, int, int]] = field(default_factory=dict)
    session_ratios: tuple[float, ...] = ()
    # une escale plus longue qu'une pause de minage n'est plus une escale (`[verification] mining_idle_minutes`)
    idle_seconds: float = 0.0
    extraction_history: mining_attribution.MiningHistory | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )
    laser_resources: MiningLoopMeasures | None = field(default=None, kw_only=True, repr=False, compare=False)

    @cached_property
    def acquisition_routes(self) -> dict[tuple[int, int, int], list[AcquisitionTripSample]]:
        """Group physical samples once for the whole ranking, independently of the number of outfits."""
        routes = {}
        for loop in self.loops:
            if loop.acquisition_trip and loop.source is not None and loop.target is not None and loop.sale_stop:
                key = (loop.source, loop.target, loop.sale_stop.market_id)
                routes.setdefault(key, []).append(loop.acquisition_trip)
        return routes

    def complete(self) -> list[MiningLoop]:
        return [loop for loop in self.loops if not loop.broken]

    def focused(self, source: int | None, commodity: str | None) -> list[MiningLoop]:
        """Select completed loops in this extraction system whose largest refined component was the requested
        commodity. Return an empty result when the commodity is unavailable.
        """
        if source is None or not commodity:
            return []
        return [loop for loop in self.complete() if loop.source == source and loop.main_commodity == commodity]

    def drones_per_ton(
        self, address: int | None, name: str = "", commodity: str | None = None
    ) -> tuple[float, str] | None:
        """Drones par tonne raffinée là où l'on mine : tes boucles de ce système qui visaient `commodity`, sinon tes
        sessions dans ce système (au moins `MIN_TONS` t), sinon la médiane de tes sessions ; None sans aucune."""
        where = prose.text(N_(" à {0}"), prose.native(name, "")) if name else ""
        aimed = [loop for loop in self.focused(address, commodity) if loop.drones_per_ton is not None]
        if aimed and commodity:
            launched = sum(loop.drones.launched for loop in aimed)
            tons = sum(loop.tons for loop in aimed)
            return (
                launched / tons,
                prose.counted_text(
                    (
                        lambda _args: (
                            Ctx(
                                "ranking.e3-491.count.pp",
                                "mesuré{0} sur ta(tes) {1} boucle(s) de {2} : {3} drones pour {4} t",
                                *_args,
                            ),
                            Ctx(
                                "ranking.e3-491.count.sp",
                                "mesuré{0} sur ta(tes) {1} boucle(s) de {2} : {3} drones pour {4} t",
                                *_args,
                            ),
                            Ctx(
                                "ranking.e3-491.count.ps",
                                "mesuré{0} sur ta(tes) {1} boucle(s) de {2} : {3} drones pour {4} t",
                                *_args,
                            ),
                            Ctx(
                                "ranking.e3-491.count.ss",
                                "mesuré{0} sur ta(tes) {1} boucle(s) de {2} : {3} drones pour {4} t",
                                *_args,
                            ),
                        )
                    )(
                        (
                            prose.native(where, ""),
                            prose.native(len(aimed), ""),
                            prose.native(prose.term("commodity", commodity), ""),
                            prose.native(_num(launched), ""),
                            prose.native(_num(tons), ""),
                        )
                    ),
                    (prose.count_ref(1), prose.count_ref(3)),
                ),
            )
        found = self.site_drones.get(int(address)) if address is not None else None
        if found is not None and found[1] >= MIN_TONS and found[0] > 0:
            launched, tons, sessions = found
            return (
                launched / tons,
                prose.counted_text(
                    (
                        lambda _args: (
                            Ctx("ranking.e3-492.count.pp", "mesuré{0} : {1} drones pour {2} t, {3} session(s)", *_args),
                            Ctx("ranking.e3-492.count.sp", "mesuré{0} : {1} drones pour {2} t, {3} session(s)", *_args),
                            Ctx("ranking.e3-492.count.ps", "mesuré{0} : {1} drones pour {2} t, {3} session(s)", *_args),
                            Ctx("ranking.e3-492.count.ss", "mesuré{0} : {1} drones pour {2} t, {3} session(s)", *_args),
                        )
                    )(
                        (
                            prose.native(where, ""),
                            prose.native(_num(launched), ""),
                            prose.native(_num(tons), ""),
                            prose.native(sessions, ""),
                        )
                    ),
                    (prose.count_ref(1), prose.count_ref(3)),
                ),
            )
        if self.session_ratios:
            value = float(median(self.session_ratios))
            return value, prose.plural_text(
                Nn_("médiane de tes {0} sessions", "médiane de tes {0} sessions"),
                prose.count_ref(0),
                prose.native(len(self.session_ratios), ""),
            )
        return None

    def syntheses(self, address: int | None, commodity: str | None = None) -> tuple[int, int] | None:
        """Tes synthèses de drones par boucle dans ce système d'extraction (celles qui visaient `commodity` d'abord) :
        (médiane, boucles) ; None sans boucle."""
        found = [loop.drones.syntheses for loop in self.focused(address, commodity)]
        if not found:
            found = [
                loop.drones.syntheses for loop in self.complete() if loop.source == address and address is not None
            ]
        if not found:
            return None
        return int(round(median(found))), len(found)

    def legs(self, source: int, target: int, commodity: str | None = None) -> Legs | None:
        """Le trajet mesuré de `source` à `target` (sur tes boucles qui visaient `commodity` quand il y en a) : le
        trajet jusqu'au premier amarrage, la vente (ses escales et les trajets entre elles), le retour de `target` à
        `source` quand une boucle l'a fait. None sans boucle mesurée entre les deux."""
        pair = [
            loop
            for loop in self.complete()
            if loop.source == source and loop.target == target and loop.phases.get("transit", 0.0) > 0
        ]
        aimed = [loop for loop in pair if commodity and loop.main_commodity == commodity]
        pair = aimed or pair
        if not pair:
            return None
        back = [
            loop.phases["return"]
            for loop in self.complete()
            if loop.source == source and loop.origin == target and loop.phases.get("return", 0.0) > 0
        ]
        sale = [loop.phases["sale"] for loop in pair if loop.phases.get("sale", 0.0) > 0]
        stations = [loop.sale_stop.station for loop in pair if loop.sale_stop is not None]
        return Legs(
            transit=float(median(loop.phases["transit"] for loop in pair)),
            back=float(median(back)) if back else None,
            sale=float(median(sale)) if sale else 0.0,
            loops=len(pair),
            returns=len(back),
            search=float(median(loop.phases.get("search", 0.0) for loop in pair)),
            markets=max(loop.markets for loop in pair),
            sale_station=stations[-1] if stations else None,
            sale_stops=max(1, max(len(loop.sale_stops) for loop in pair)),
            commodity=commodity if aimed else None,
        )

    def sale_stop(self, target: int, *, drones: bool) -> tuple[float, int] | None:
        """Return the median duration and number of measured sale stops in the system. When requested, restrict the
        sample to stops that also restocked limpets. Exclude stops longer than the mining-pause threshold.
        """
        found = [
            stop.seconds
            for loop in self.complete()
            for stop in loop.sale_stops
            if stop.system == target
            and stop.seconds > 0
            and (not self.idle_seconds or stop.seconds <= self.idle_seconds)
            and (not drones or stop.drones_bought > 0)
        ]
        return (float(median(found)), len(found)) if found else None

    def rhino_trip(self) -> tuple[float, int] | None:
        """Le trajet de tes boucles au Rhino, partout : du retour à bord au premier amarrage, la vente, puis le retour
        au corps (mesuré, sinon compté comme l'aller) ; (médiane en secondes, boucles), None sans boucle au Rhino."""
        found = [
            loop.phases.get("transit", 0.0)
            + loop.phases.get("sale", 0.0)
            + (loop.phases.get("return", 0.0) or loop.phases.get("transit", 0.0))
            for loop in self.complete()
            if loop.vehicle and loop.phases.get("transit", 0.0) > 0
        ]
        return (float(median(found)), len(found)) if found else None

    def restock(self) -> tuple[float, int] | None:
        """Le détour aux drones (aller, achat, retour à l'anneau) mesuré sur tes boucles : (médiane, boucles)."""
        found = [loop.phases["restock"] for loop in self.complete() if loop.phases.get("restock", 0.0) > 0]
        return (float(median(found)), len(found)) if found else None


# --- une boucle mesurée, refaite soute pleine de drones ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Projection:
    """Une boucle mesurée refaite partie soute pleine de drones : la soute qu'elle permet, le minage au débit mesuré, le
    trajet compté (jusqu'à la vente, la vente, le retour mesuré ou estimé comme l'aller, le détour aux drones quand
    aucune escale de vente n'a le réarmement), les mérites et points au rendement de la boucle."""

    hold: HoldPlan
    mining_seconds: float
    trip_seconds: float
    seconds: float
    merits: float
    points: float
    back_measured: bool
    detour_seconds: float

    @property
    def merits_per_hour(self) -> float:
        return self.merits / (self.seconds / 3600.0) if self.seconds > 0 else 0.0

    @property
    def points_per_hour(self) -> float:
        return self.points / (self.seconds / 3600.0) if self.seconds > 0 else 0.0


def project(
    loop: MiningLoop, measures: MiningLoopMeasures, rules: GameRules, *, capacity: int | None = None
) -> Projection | None:
    """Project a measured loop with the chosen hold initially full of limpets. Include synthesis, extraction, sale
    stops, return travel and any required rearm detour. Exclude price searches and reconnects. Missing hold
    size, throughput or limpet consumption prevents a projection.
    """
    hold_size = capacity or loop.capacity
    ratio = loop.drones_per_ton
    rate = loop.tons_per_hour
    if not hold_size or ratio is None or not rate or not loop.tons:
        return None
    plan = hold_plan(int(hold_size), ratio, loop.drones.syntheses, rules.drones)
    mining = plan.tons / rate * 3600.0
    transit = loop.phases.get("transit", 0.0)
    back = loop.phases.get("return", 0.0) if not loop.first_of_chain and loop.phases.get("return", 0.0) > 0 else None
    sale = loop.phases.get("sale", 0.0)
    detour = 0.0
    if loop.rearm_station is None:
        detour = loop.phases.get("restock", 0.0)
        if not detour:
            found = measures.restock()
            detour = found[0] if found else 0.0
    trip = transit + sale + (back if back is not None else transit) + detour + loop.phases.get("between", 0.0)
    per_ton = loop.merits / loop.sold_tons if loop.sold_tons else 0.0
    points_per_ton = loop.points / loop.sold_tons if loop.sold_tons else 0.0
    return Projection(
        hold=plan,
        mining_seconds=mining,
        trip_seconds=trip,
        seconds=mining + trip,
        merits=per_ton * plan.tons,
        points=points_per_ton * plan.tons,
        back_measured=back is not None,
        detour_seconds=detour,
    )


@dataclass(frozen=True, slots=True)
class Stopped:
    """Une boucle au Rhino refaite arrêtée quand le vaisseau et le Rhino portaient ensemble ce que la soute du
    vaisseau peut prendre : son temps compté sans le minage d'au-delà (jusqu'au retour à bord), les mêmes mérites et
    points (le minerai d'au-delà est largué pour s'amarrer, il ne s'est pas vendu)."""

    seconds: float
    merits: float
    points: float

    @property
    def merits_per_hour(self) -> float:
        return self.merits / (self.seconds / 3600.0) if self.seconds > 0 else 0.0

    @property
    def points_per_hour(self) -> float:
        return self.points / (self.seconds / 3600.0) if self.seconds > 0 else 0.0


def stopped(loop: MiningLoop) -> Stopped | None:
    """Return the loop's measured duration up to a full ship hold, removing time spent mining beyond capacity.
    Return None if the fill point or the subsequent mining interval was not observed.
    """
    if not loop.vehicle or loop.over_seconds <= 0 or loop.hold_full_at is None:
        return None
    seconds = max(0.0, loop.counted_seconds - loop.over_seconds)
    if seconds < 60:
        return None
    return Stopped(seconds, float(loop.merits), loop.points)


def _loop_ui_value(formatter: Callable[..., Any], context: prose.RankProseContext, *values: Any) -> str:
    """Render an existing numeric or material formatter in the captured context."""
    with terms.using(context.terms_code), prose.structured():
        value = formatter(*values)
    return prose.render(value, context)


def _stopped_ui_text(loop: MiningLoop, found: Stopped | None, context: prose.RankProseContext) -> str:
    """Describe an already computed full-hold result without recalculating it."""
    if found is None or loop.hold_full_at is None:
        return "-"
    lang = context.lang
    text = lang.tr(N_("arrêtée au plein, à {0} UTC : ≈ {1}")).format(
        loop.hold_full_at[11:16], _loop_ui_value(minutes, context, found.seconds)
    )
    if found.points:
        text += lang.tr(N_(", {0} points/h")).format(_loop_ui_value(_num, context, found.points_per_hour))
    if found.merits:
        text += lang.tr(N_(" ({0} mérites/h)")).format(_loop_ui_value(_num, context, found.merits_per_hour))
    text += lang.tr(N_(" ; au-delà, {0} de minage")).format(_loop_ui_value(minutes, context, loop.over_seconds))
    if loop.ejected_tons:
        text += lang.tr(N_(" et {0} t larguées")).format(loop.ejected_tons)
    return text


def _phases_ui_text(loop: MiningLoop, context: prose.RankProseContext) -> str:
    """Project counted phase labels while preserving their canonical order and guards."""
    lang = context.lang
    parts = []
    for key in PHASES:
        if key not in COUNTED or not loop.phases[key]:
            continue
        text = lang.tr(N_("{0} {1}")).format(
            lang.tr(PHASE_WORDS[key]), _loop_ui_value(minutes, context, loop.phases[key])
        )
        if key == "sale" and len(loop.sale_stops) > 1:
            count = len(loop.sale_stops)
            text += lang.ntr(*Nn_(" ({0} escale)", " ({0} escales)"), count).format(count)
        parts.append(text)
    return ", ".join(parts) or "-"


def _excluded_ui_text(loop: MiningLoop, context: prose.RankProseContext) -> str:
    """Project the existing excluded phases without changing the measured boundary."""
    lang = context.lang
    parts = []
    for key in PHASES:
        value = loop.phases.get(key, 0.0)
        if key in COUNTED or not value:
            continue
        text = lang.tr(N_("{0} {1}")).format(lang.tr(PHASE_WORDS[key]), _loop_ui_value(minutes, context, value))
        if key == "search" and loop.searched:
            count = loop.markets
            text += lang.ntr(*Nn_(" ({0} marché)", " ({0} marchés)"), count).format(count)
        parts.append(text)
    return ", ".join(parts) or "-"


def _drones_ui_text(loop: MiningLoop, context: prose.RankProseContext) -> str:
    """Project the received limpet counts and explicit game-client terms."""
    d, lang, code = loop.drones, context.lang, context.terms_code
    if loop.vehicle and not (d.bought or d.sold or d.syntheses or d.launched or d.ejected):
        return lang.tr(N_("aucun : minage au Rhino"))
    parts = []
    if d.start:
        parts.append(lang.tr(N_("{0} en soute au départ")).format(d.start))
    if d.bought:
        parts.append(lang.ntr(*Nn_("{0} acheté", "{0} achetés"), d.bought).format(d.bought))
    if d.sold:
        parts.append(lang.ntr(*Nn_("{0} revendu", "{0} revendus"), d.sold).format(d.sold))
    if d.syntheses:
        stuff = _loop_ui_value(materials_text, context, d.materials)
        detail = lang.ntr(*Nn_("{0} drone", "{0} drones"), d.synthesized).format(d.synthesized)
        if stuff:
            detail += ", " + stuff
        parts.append(
            lang.ntr(*Nn_("{0} synthèse ({1})", "{0} synthèses ({1})"), d.syntheses).format(d.syntheses, detail)
        )
    kinds = [
        lang.tr(N_("{0} {1}")).format(terms.term("limpet", "Prospector", code), d.prospectors),
        lang.tr(N_("{0} {1}")).format(terms.term("limpet", "Collection", code), d.collectors),
    ]
    if d.others:
        kinds.append(lang.tr(N_("autres {0}")).format(d.others))
    parts.append(lang.ntr(*Nn_("{0} lancé ({1})", "{0} lancés ({1})"), d.launched).format(d.launched, ", ".join(kinds)))
    if d.ejected:
        parts.append(lang.ntr(*Nn_("{0} largué", "{0} largués"), d.ejected).format(d.ejected))
    text = ", ".join(parts)
    if d.gap > 0:
        text += lang.tr(N_(" ; soute relue par le jeu : {0} de plus que ce compte")).format(d.gap)
    elif d.gap < 0:
        text += lang.tr(N_(" ; soute relue par le jeu : {0} de moins que ce compte (perdus)")).format(-d.gap)
    return text


def _reconnect_ui_text(loop: MiningLoop, flight_seconds: float | None, context: prose.RankProseContext) -> str:
    """Describe the original reconnect samples with explicit UI grammar."""
    lang, code = context.lang, context.terms_code
    parts = []
    for item in loop.reconnects:
        text = lang.tr(N_("reconnexion à {0} : temps perdu {1}")).format(
            item.at[11:16], _loop_ui_value(minutes, context, item.seconds)
        )
        if item.in_flight:
            window = (
                lang.tr(N_(" dans les {0} d'avant")).format(_loop_ui_value(minutes, context, flight_seconds))
                if flight_seconds
                else ""
            )
            text += ", " + lang.ntr(
                *Nn_(
                    "{0} : {1} lancement{2} (en vol, choix d'Emerit)",
                    "{0} : {1} lancements{2} (en vol, choix d'Emerit)",
                ),
                item.in_flight,
            ).format(terms.term("limpet", "Collection", code), item.in_flight, window)
        if item.hold_gap:
            count = abs(item.hold_gap)
            text += (
                lang.ntr(
                    *Nn_(
                        ", soute relue : {0} drone de plus que le compte",
                        ", soute relue : {0} drones de plus que le compte",
                    ),
                    count,
                )
                if item.hold_gap > 0
                else lang.ntr(
                    *Nn_(
                        ", soute relue : {0} drone de moins que le compte",
                        ", soute relue : {0} drones de moins que le compte",
                    ),
                    count,
                )
            ).format(count)
        parts.append(text)
    return lang.tr(N_(" ; ")).join(parts)


def _projection_ui_text(projection: Projection | None, context: prose.RankProseContext) -> str:
    """Project the existing hold plan without changing any numerical protocol."""
    if projection is None:
        return "-"
    plan, lang = projection.hold, context.lang
    if plan.drones_per_ton <= 1.0:
        text = lang.ntr(
            *Nn_("{0} drone suffit pour {1} t", "{0} drones suffisent pour {1} t"), plan.start_drones
        ).format(plan.start_drones, plan.capacity)
    else:
        text = lang.ntr(
            *Nn_("{0} drone au départ : {1} t sans synthèse", "{0} drones au départ : {1} t sans synthèse"),
            plan.start_drones,
        ).format(plan.start_drones, _loop_ui_value(_num, context, plan.tons_without_synthesis))
        if plan.syntheses:
            text += lang.tr(N_(", {0} t avec tes {1}")).format(_loop_ui_value(_num, context, plan.tons), plan.syntheses)
        if plan.fill_syntheses > plan.syntheses:
            text += lang.tr(N_(" ({0} pour la remplir)")).format(plan.fill_syntheses)
    text += lang.tr(N_(" ; ≈ {0}")).format(_loop_ui_value(minutes, context, projection.seconds))
    if projection.points:
        text += lang.tr(N_(", {0} points/h")).format(_loop_ui_value(_num, context, projection.points_per_hour))
    if projection.merits:
        text += lang.tr(N_(" ({0} mérites/h)")).format(_loop_ui_value(_num, context, projection.merits_per_hour))
    return text


def stopped_text(loop: MiningLoop) -> str:
    """Describe time and yield up to a full hold, then discarded ore and extra work. Use a dash if unknown."""
    found = stopped(loop)
    if found is None or loop.hold_full_at is None:
        return "-"
    text = f"arrêtée au plein, à {loop.hold_full_at[11:16]} UTC : ≈ {minutes(found.seconds)}"
    if found.points:
        text += f", {_num(found.points_per_hour)} points/h"
    if found.merits:
        text += f" ({_num(found.merits_per_hour)} mérites/h)"
    text += f" ; au-delà, {minutes(loop.over_seconds)} de minage"
    if loop.ejected_tons:
        text += f" et {loop.ejected_tons} t larguées"
    return text


def phases_text(loop: MiningLoop, *, prose_context: prose.RankProseContext | None = None) -> str:
    """« minage 44 min, trajet jusqu'à la vente 6,4 min, vente 2,8 min, détour aux drones 9,1 min » : ce que
    l'estimation compte ; « vente 5,4 min (2 escales) » quand une seconde escale vendait mieux que la principale."""
    if prose_context is not None:
        return _phases_ui_text(loop, prose_context)
    parts = []
    for key in PHASES:
        if key not in COUNTED or not loop.phases[key]:
            continue
        text = f"{PHASE_WORDS[key]} {minutes(loop.phases[key])}"
        if key == "sale" and len(loop.sale_stops) > 1:
            text += f" ({len(loop.sale_stops)} escales)"
        parts.append(text)
    return ", ".join(parts) or "-"


def excluded_text(loop: MiningLoop, *, prose_context: prose.RankProseContext | None = None) -> str:
    """« recherche des prix 7,7 min (3 marchés), reconnexion 1,4 min, début de partie 5,5 min » : ce qu'elle exclut."""
    if prose_context is not None:
        return _excluded_ui_text(loop, prose_context)
    parts: list[str] = []
    for key in PHASES:
        value = loop.phases.get(key, 0.0)
        if key in COUNTED or not value:
            continue
        text = f"{PHASE_WORDS[key]} {minutes(value)}"
        if key == "search" and loop.searched:
            text += f" ({loop.markets} marchés)"
        parts.append(text)
    return ", ".join(parts) or "-"


def drones_text(loop: MiningLoop, *, prose_context: prose.RankProseContext | None = None) -> str:
    """Describe measured limpet consumption and supply during the mining loop."""
    if prose_context is not None:
        return _drones_ui_text(loop, prose_context)
    d = loop.drones
    if loop.vehicle and not (d.bought or d.sold or d.syntheses or d.launched or d.ejected):
        return "aucun : minage au Rhino"
    parts: list[str] = []
    if d.start:
        parts.append(f"{d.start} en soute au départ")
    if d.bought:
        parts.append(f"{d.bought} achetés")
    if d.sold:
        parts.append(f"{d.sold} revendus")
    if d.syntheses:
        stuff = materials_text(d.materials)
        parts.append(f"{d.syntheses} synthèse(s) ({d.synthesized} drones{', ' + stuff if stuff else ''})")
    kinds = [
        f"{terms.term('limpet', 'Prospector')} {d.prospectors}",
        f"{terms.term('limpet', 'Collection')} {d.collectors}",
    ]
    if d.others:
        kinds.append(f"autres {d.others}")
    parts.append(f"{d.launched} lancés ({', '.join(kinds)})")
    if d.ejected:
        parts.append(f"{d.ejected} largués")
    text = ", ".join(parts)
    if d.gap > 0:
        text += f" ; soute relue par le jeu : {d.gap} de plus que ce compte"
    elif d.gap < 0:
        text += f" ; soute relue par le jeu : {-d.gap} de moins que ce compte (perdus)"
    return text


def reconnect_text(
    loop: MiningLoop, flight_seconds: float | None = None, *, prose_context: prose.RankProseContext | None = None
) -> str:
    """Summarise collector reconstruction and its uncertainty at a reconnect."""
    if prose_context is not None:
        return _reconnect_ui_text(loop, flight_seconds, prose_context)
    parts: list[str] = []
    for item in loop.reconnects:
        text = f"reconnexion à {item.at[11:16]} : {minutes(item.seconds)} perdue(s)"
        if item.in_flight:
            window = f" dans les {minutes(flight_seconds)} d'avant" if flight_seconds else ""
            text += (
                f", {terms.term('limpet', 'Collection')} : {item.in_flight} lancé(s){window} (en vol, choix d'Emerit)"
            )
        if item.hold_gap:
            word = "de plus" if item.hold_gap > 0 else "de moins"
            text += f", soute relue : {abs(item.hold_gap)} drone(s) {word} que le compte"
        parts.append(text)
    return " ; ".join(parts)


def _history(measures: MiningLoopMeasures, address: int | None, since: str | None) -> tuple[MiningLoop, ...]:
    """Loops that touched the selected system and started within the selected period, before pagination."""
    if address is None and since is None:
        return measures.loops
    return tuple(
        loop
        for loop in measures.loops
        if (address is None or address in (loop.source, loop.target, loop.origin))
        and (since is None or str(loop.started_at) >= since)
    )


def summary(measures: MiningLoopMeasures, address: int | None = None, *, since: str | None = None) -> dict[str, Any]:
    """Summarize the same loop history as the Mining sessions table regardless of its row limit."""
    loops = _history(measures, address, since)
    ratios = [loop.drones_per_ton for loop in loops if loop.drones_per_ton is not None]
    return {
        "loops": len(loops),
        "drones_per_ton": round(float(median(ratios)), 2) if ratios else None,
        "reconnects": sum(len(loop.reconnects) for loop in loops),
        "reconnect_s": round(sum(r.seconds for loop in loops for r in loop.reconnects)),
        "bought": sum(loop.drones.bought for loop in loops),
        "syntheses": sum(loop.drones.syntheses for loop in loops),
    }


def projection_text(projection: Projection | None, *, prose_context: prose.RankProseContext | None = None) -> str:
    """Describe starting limpets, synthesis needs, achievable tonnes, trip time and rewards."""
    if prose_context is not None:
        return _projection_ui_text(projection, prose_context)
    if projection is None:
        return "-"
    plan = projection.hold
    if plan.drones_per_ton <= 1.0:
        text = f"{plan.start_drones} drones suffisent pour {plan.capacity} t"
    else:
        text = f"{plan.start_drones} drones au départ : {_num(plan.tons_without_synthesis)} t sans synthèse"
        if plan.syntheses:
            text += f", {_num(plan.tons)} t avec tes {plan.syntheses}"
        if plan.fill_syntheses > plan.syntheses:
            text += f" ({plan.fill_syntheses} pour la remplir)"
    text += f" ; ≈ {minutes(projection.seconds)}"
    if projection.points:
        text += f", {_num(projection.points_per_hour)} points/h"
    if projection.merits:
        text += f" ({_num(projection.merits_per_hour)} mérites/h)"
    return text


LOOP_TEXT_FIELDS = ("drones_text", "phases_text", "excluded_text", "reconnect_text", "projection_text")


def _canonical_loop_texts(loop: MiningLoop, projection: Projection | None, rules: GameRules) -> dict[str, str]:
    """Receive the five legacy fields from their original six pure owners."""
    return {
        "drones_text": drones_text(loop),
        "phases_text": phases_text(loop),
        "excluded_text": excluded_text(loop),
        "reconnect_text": reconnect_text(loop, rules.drones.reconnect_flight_seconds),
        "projection_text": stopped_text(loop) if loop.vehicle else projection_text(projection),
    }


def rows(
    measures: MiningLoopMeasures,
    rules: GameRules,
    address: int | None = None,
    *,
    limit: int = 30,
    since: str | None = None,
    prose_context: prose.RankProseContext | None = None,
) -> list[dict[str, Any]]:
    """Tes boucles mesurées, les plus récentes d'abord (celles qui touchent `address` quand il est donné, commencées
    depuis `since`, un horodatage UTC, quand il l'est), avec leurs textes et leur reprise soute pleine de drones :
    l'onglet Sessions de minage du Bilan et `emerit trials`. `limit` à 0 : toutes."""
    found = _history(measures, address, since)
    out: list[dict[str, Any]] = []
    for loop in reversed(found[-limit:] if limit else found):
        projection = project(loop, measures, rules)
        halted = stopped(loop)
        entry = loop.as_dict()
        if prose_context is None:
            text_fields = _canonical_loop_texts(loop, projection, rules)
        else:
            with terms.using(prose_context.terms_code):
                text_fields = _canonical_loop_texts(loop, projection, rules)
        entry.update(
            **text_fields,
            stopped=None
            if halted is None
            else {
                "seconds": round(halted.seconds),
                "merits_per_hour": round(halted.merits_per_hour),
                "points_per_hour": round(halted.points_per_hour),
                "over_s": round(loop.over_seconds),
                "full_at": loop.hold_full_at,
            },
            projection=None
            if projection is None
            else {
                "tons_without_synthesis": projection.hold.tons_without_synthesis,
                "tons": projection.hold.tons,
                "syntheses": projection.hold.syntheses,
                "fill_syntheses": projection.hold.fill_syntheses,
                "fill_materials": dict(projection.hold.fill_materials),
                "start_drones": projection.hold.start_drones,
                "seconds": round(projection.seconds),
                "mining_s": round(projection.mining_seconds),
                "trip_s": round(projection.trip_seconds),
                "merits": round(projection.merits),
                "points": round(projection.points, 1),
                "merits_per_hour": round(projection.merits_per_hour),
                "points_per_hour": round(projection.points_per_hour),
                "back_measured": projection.back_measured,
            },
        )
        if prose_context is not None:
            entry["_canonical_texts"] = dict(text_fields)
            entry.update(
                drones_text=drones_text(loop, prose_context=prose_context),
                phases_text=phases_text(loop, prose_context=prose_context),
                excluded_text=excluded_text(loop, prose_context=prose_context),
                reconnect_text=reconnect_text(loop, rules.drones.reconnect_flight_seconds, prose_context=prose_context),
                projection_text=(
                    _stopped_ui_text(loop, halted, prose_context)
                    if loop.vehicle
                    else projection_text(projection, prose_context=prose_context)
                ),
            )
        out.append(entry)
    return out


def render_lines(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    """Les boucles en texte (`emerit trials`) : une ligne par boucle, ses drones, son temps, sa reprise."""
    lines: list[str] = []
    for entry in entries:
        where = f"{entry['source_name']} → {entry['target_name']}"
        stations = entry.get("sale_stations") or ([entry["sale_station"]] if entry.get("sale_station") else [])
        if stations:
            where += f" ({', '.join(stations)})"
        head = f"{str(entry['started_at'])[:16].replace('T', ' ')}  {where} : {entry['tons']} t"
        if entry.get("ejected_tons"):
            head += f" ({entry['ejected_tons']} larguées)"
        if entry.get("merits"):
            head += f", {_num(entry['merits'])} mérites"
            if entry.get("points"):
                head += f" (≈ {_num(entry['points'])} points)"
        if entry.get("drones_per_ton") is not None:
            head += f", {_dec(float(entry['drones_per_ton']), 2)} drone/t"
        lines.append(head)
        lines.append(f"    drones : {entry['drones_text']}")
        lines.append(f"    temps compté : {entry['phases_text']} ; exclu : {entry['excluded_text']}")
        if entry.get("reconnect_text"):
            lines.append(f"    {entry['reconnect_text']}")
        if entry.get("projection_text") and entry["projection_text"] != "-":
            label = "soute du vaisseau pleine" if entry.get("vehicle") else "soute pleine de drones"
            lines.append(f"    {label} : {entry['projection_text']}")
    return lines
