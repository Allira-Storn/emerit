# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Emplacements d'extraction au sol, et le relevé du corps au gisement, sans fenêtre.

Un corps annonce son nombre d'emplacements (`bodies.mining_locations`) ; tu en notes certains (leur numéro, leurs
minerais et leurs gisements, leur position, leur état) ; chaque récolte du Rhino a sa position (`ground_samples`, lue
dans `Status.json` au moment de la récolte). Ce module range les récoltes par emplacement (à l'emplacement de leur
sortie numérotée d'abord, jusqu'à la portée des foreuses, `ground_sorties`), en tire les gisements de l'emplacement
(les récoltes à moins de 150 m du centre de l'un, `harvest_deposits`) et leurs foreuses (les positions de récolte
distinctes), y range les gisements que tu notes et les captures d'écran à qualifier (`ground_deposits`), leur donne
leurs lettres, qui ne changent plus (`ground_letters`, D232), mesure la distance et le cap depuis ta position sur la
sphère du corps, la portée de tes foreuses (`rig_range`), lit des coordonnées tapées et le numéro d'une cible.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import groupby
from typing import Any

from emerit import terms
from emerit.powerplay import parse_timestamp


def volcanism_reading(raw: Any, at: str | None, *, scan: bool) -> tuple[str, str | None, str | None] | None:
    """A missing field is unknown. An empty string explicitly means none only in a journal Scan."""
    if not isinstance(raw, str) or len(raw) > 100:
        return None
    if scan and raw == "":
        return "none", None, at
    value = " ".join(raw.casefold().split())
    first, _, rest = value.partition(" ")
    intensity = terms.canonical("volcanism_intensity", first)
    if intensity:
        value = rest
    kind = terms.canonical("volcanism", value) or terms.canonical("volcanism", value.removesuffix(" volcanism"))
    if not kind or (kind == "none" and intensity):
        return None
    return kind, intensity, at


GROUND_SPOT_RADIUS_M = 500.0  # une récolte à moins de cette distance d'un emplacement noté lui revient
DRILL_SEPARATION_M = 30.0  # deux récoltes plus éloignées l'une de l'autre : deux foreuses, deux gisements
# un gisement : les récoltes à moins de ce rayon de son centre (défaut de `[mining.rhino] deposit_radius_m`, D229)
DEPOSIT_RADIUS_M = 150.0
# une sortie numérotée prend ses récoltes, ses captures et « Noter ici » jusqu'à cette distance de son emplacement, la
# portée des foreuses (défaut de `[mining.rhino] rig_range_m`, D232) ; au-delà, la règle des 500 m, puis « à numéroter »
RIG_RANGE_M = 4500.0
# Share one sequence of deposit letters across all unnumbered groups on a body.
LOOSE_HOME = "loose"
# les foreuses du Rhino (défaut de `[mining.rhino] max_rigs`) : jamais plus de positions de foreuse à la fois (D231)
MAX_RIGS = 6
RIG_RECOVERY_META_KEY = "ground:rigs_recovered"
# une position récoltée une seule fois, plus de ces minutes avant la dernière récolte, n'était pas une foreuse au
# travail : un essai de pose, une foreuse aussitôt déplacée ; plus récente, c'est peut-être celle qu'on vient de poser
# (un cycle de foreuse et demi, `[mining.rhino] rig_cycle_minutes` : 5,9 min)
SINGLE_HARVEST_MINUTES = 9.0
# deux récoltes plus éloignées dans le temps : deux sorties, les foreuses de la première relevées entre les deux
SORTIE_GAP_MINUTES = 30.0
STATES = ("exhausted", "skip")  # épuisé, sans intérêt ; None : à exploiter
# d'où vient un gisement (D229) : tes récoltes (automatique), ton scanner (noté par toi), une capture d'écran (F10)
HARVEST, SCANNER, SCREENSHOT = "harvest", "scanner", "screenshot"
CAPTURE = "capture"  # une capture d'écran pas encore qualifiée (son minerai à choisir)
MATCHED_CAPTURE = "matched_capture"
# ce que propose une capture tout près d'un gisement connu : un gisement noté prend sa position, un gisement de tes
# récoltes est « le même »
UPDATE, SAME = "update", "same"
# ce qui fait d'une cible un emplacement d'extraction (le nom du jeu, brut ou dans les deux langues)
MINING_DESTINATION_WORDS = ("planetarymininglocation", "extraction", "mining location", "#index=")

# le numéro en fin de nom : « #index=17; » (brut), « (17) » (traduit, relevé le 06/10/2026), « #3 », « n° 3 », « 3 »
_NUMBER = re.compile(r"(?:#index=|#|n[°º]\s*|no\.?\s*|\(|\b)(\d{1,3})\s*\)?\s*;?\s*$", re.IGNORECASE)
# une coordonnée tapée : un signe, des chiffres, la virgule ou le point décimal (D220)
_COORDINATE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
# ce qui sépare la latitude de la longitude, du plus sûr au plus ambigu (D220, `spec_guidage_sol.md`, section 7) : une
# barre ou un point-virgule (avec ou sans espaces), un tiret entouré d'espaces, des espaces, une virgule, un tiret collé
COORDINATE_SEPARATORS = ("/", ";", " - ", " ", ",", "-")
# les signes moins qu'un texte collé porte : le « − » typographique, les tirets d'un traitement de texte
MINUS_SIGNS = ("−", "–", "‒", "—")
UNREADABLE = "unreadable"  # pourquoi des coordonnées sont refusées : illisibles, ou deux lectures possibles
AMBIGUOUS = "ambiguous"


@dataclass(slots=True)
class Deposit:
    """Un minerai vu à un emplacement : son symbole (`thortveitite`) ou le nom tapé. Ni sa taille (« S », « M », « L »,
    D215 ; retirée par D242) ni son nombre de gisements (« ×3 », retiré par la décision 52) ne se notent plus : ce qui
    compte est le nombre de foreuses qu'un gisement fait travailler, que tes récoltes disent (`drill_peak`), et chaque
    gisement a sa ligne."""

    commodity: str

    def as_dict(self) -> dict[str, Any]:
        return {"commodity": self.commodity}


@dataclass(slots=True)
class Spot:
    """Un emplacement noté : son identifiant en base (None : pas encore enregistré), son corps, son numéro."""

    id: int | None
    body: str
    number: int | None
    latitude: float | None = None
    longitude: float | None = None
    deposits: list[Deposit] = field(default_factory=list)
    state: str | None = None
    note: str | None = None
    updated_at: str | None = None
    source: str = "manual"

    @property
    def located(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass(frozen=True, slots=True)
class Sample:
    """Une récolte notée : son instant, son corps, sa position, son minerai, ses tonnes, le rayon du corps."""

    at: str
    body: str
    latitude: float
    longitude: float
    commodity: str | None
    tonnes: int
    radius: float | None
    sortie_interval: tuple[str, ...] | None = None
    ordinal: int = 0
    commander_scope: str | None = None
    system_address: int | None = None
    body_id: int | None = None
    breakdown: tuple[tuple[str, int], ...] = ()

    @property
    def key(self) -> str:
        """Keep old anchors unchanged even when multiple harvests share a timestamp."""
        return f"{self.at}:{self.ordinal}" if self.ordinal else self.at

    @property
    def context(self) -> tuple[str | None, int | None, str, int | None]:
        return self.commander_scope, self.system_address, self.body, self.body_id

    @property
    def minerals(self) -> tuple[tuple[str, int], ...]:
        """Only attributed tonnes. An unknown fraction remains in the overall total."""
        if self.commodity and self.tonnes > 0:
            return ((self.commodity, self.tonnes),)
        return self.breakdown


@dataclass(slots=True)
class GroundDeposit:
    """Un gisement noté (`ground_deposits`, D229) : sa position précise, son minerai (None : une capture à qualifier),
    d'où il vient (`SCANNER` : noté par toi ; `SCREENSHOT` : une capture d'écran), son emplacement quand il est fixé
    (None : rangé par sa position), son état et ta note. Ses colonnes `size` (D242) et `count` (décision 52) ne se
    lisent plus et ne s'écrivent plus."""

    id: int | None
    body: str
    latitude: float
    longitude: float
    spot_id: int | None = None
    commodity: str | None = None
    source: str = SCANNER
    state: str | None = None
    note: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    radius: float | None = None
    capture_separate: bool = False
    sortie_interval: tuple[str, ...] | None = None

    @property
    def to_qualify(self) -> bool:
        """Une capture dont le minerai reste à choisir."""
        return self.commodity is None


@dataclass(frozen=True, slots=True)
class Sortie:
    """Une sortie du Rhino numérotée (`ground_sorties`, D229) : lancée sur le corps du dernier emplacement ciblé depuis
    le vaisseau, dans l'heure ; son numéro, la fin de la sortie (None : en cours), l'emplacement trouvé ou créé à sa
    première récolte."""

    launched_at: str
    body: str
    number: int
    ended_at: str | None = None
    spot_id: int | None = None

    resumptions: tuple[tuple[str, str | None], ...] = ()

    def active_since(self, at: str | None) -> str | None:
        """Identify the uninterrupted interval containing the reading."""
        if not at:
            return None
        for start, end in ((self.launched_at, self.ended_at), *self.resumptions):
            if start <= at and (end is None or at < end):
                return start
        return None

    def admits_reading(self, at: str | None, interval: tuple[str, ...]) -> bool:
        if not at or len(interval) != 2 or interval[0] != self.launched_at:
            return False
        return any(
            start == interval[1] and start <= at and (end is None or at <= end)
            for start, end in ((self.launched_at, self.ended_at), *self.resumptions)
        )

    def covers(self, at: str | None) -> bool:
        return self.active_since(at) is not None


@dataclass(frozen=True, slots=True)
class Letter:
    """Une lettre donnée à un gisement (`ground_letters`, D232) : l'emplacement qui la porte (`home` : « spot:12 », ou
    `LOOSE_HOME` pour les gisements à numéroter du corps), la lettre, ce qu'elle désigne (`anchor` : « deposit:7:<son
    instant> », un gisement noté ou une capture qualifiée, par son identifiant et l'instant de sa création, SQLite
    pouvant redonner l'identifiant d'un gisement retiré ; « harvest:<instant> », un gisement de tes récoltes par sa
    première récolte), l'instant où Emerit l'a donnée. Jamais retirée, jamais redonnée."""

    home: str
    letter: str
    anchor: str
    given_at: str


def letter_from_row(row: Mapping[str, Any]) -> Letter:
    return Letter(str(row["home"]), str(row["letter"]), str(row["anchor"]), str(row["given_at"]))


def spot_home(spot_id: int) -> str:
    """Ce qui porte les lettres des gisements d'un emplacement noté (D232)."""
    return f"spot:{int(spot_id)}"


def _point_interval(raw: Any) -> tuple[str, ...] | None:
    """NULL is a historical timestamp-only reading. An empty array explicitly records no numbered launch."""
    if raw is None:
        return None
    try:
        interval = json.loads(raw)
    except (TypeError, ValueError):
        return ()
    return (
        tuple(interval)
        if isinstance(interval, list) and len(interval) == 2 and all(isinstance(v, str) and v for v in interval)
        else ()
    )


def ground_deposit_from_row(row: Mapping[str, Any]) -> GroundDeposit:
    return GroundDeposit(
        id=int(row["id"]),
        body=str(row["body_name"]),
        latitude=float(row["latitude"]),
        longitude=float(row["longitude"]),
        spot_id=int(row["spot_id"]) if row.get("spot_id") is not None else None,
        commodity=str(row["commodity"]) if row.get("commodity") else None,
        source=SCREENSHOT if row.get("source") == SCREENSHOT else SCANNER,
        state=str(row["state"]) if row.get("state") in STATES else None,
        note=str(row["note"]) if row.get("note") else None,
        created_at=str(row["created_at"]) if row.get("created_at") else None,
        updated_at=str(row["updated_at"]) if row.get("updated_at") else None,
        radius=float(row["radius"]) if row.get("radius") is not None else None,
        capture_separate=bool(row.get("capture_separate")),
        sortie_interval=_point_interval(row.get("sortie_interval")),
    )


def sortie_from_row(row: Mapping[str, Any]) -> Sortie:
    intervals = row.get("resumptions") or ()
    if isinstance(intervals, str):
        intervals = json.loads(intervals)
    return Sortie(
        launched_at=str(row["launched_at"]),
        body=str(row["body_name"]),
        number=int(row["number"]),
        ended_at=str(row["ended_at"]) if row.get("ended_at") else None,
        spot_id=int(row["spot_id"]) if row.get("spot_id") is not None else None,
        resumptions=tuple((start, end) for start, end in intervals),
    )


def sortie_number(
    target: Mapping[str, Any] | None, launched_at: str, system_address: int | None, body: str | None, minutes: float
) -> int | None:
    """Le numéro d'une sortie du Rhino (D229) : celui du dernier emplacement ciblé depuis le vaisseau (`target`, la méta
    `ground:last_target`), s'il est sur ce corps de ce système et a été ciblé dans les `minutes` qui précèdent le
    lancement ; None sinon."""
    if not target or not body or system_address is None:
        return None
    number = target.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return None
    if target.get("system_address") != system_address or str(target.get("body") or "").casefold() != body.casefold():
        return None
    try:
        gap = parse_timestamp(launched_at) - parse_timestamp(str(target.get("at") or ""))
    except ValueError:
        return None
    return number if timedelta(0) <= gap <= timedelta(minutes=minutes) else None


def deposits_from_json(text: Any) -> list[Deposit]:
    """La liste des minerais d'un emplacement telle que la base la garde ; une valeur illisible : aucune. Une taille
    (« size », avant D242) ou un nombre de gisements (« count », avant la décision 52) gardés ne se lisent plus."""
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return []
    out: list[Deposit] = []
    for entry in data if isinstance(data, list) else []:
        if isinstance(entry, Mapping) and entry.get("commodity"):
            out.append(Deposit(str(entry["commodity"])))
    return out


def deposits_json(deposits: Iterable[Deposit]) -> str:
    return json.dumps([deposit.as_dict() for deposit in deposits], ensure_ascii=False)


def spot_from_row(row: Mapping[str, Any]) -> Spot:
    return Spot(
        id=int(row["id"]),
        body=str(row["body_name"]),
        number=int(row["number"]) if row.get("number") is not None else None,
        latitude=float(row["latitude"]) if row.get("latitude") is not None else None,
        longitude=float(row["longitude"]) if row.get("longitude") is not None else None,
        deposits=deposits_from_json(row.get("deposits")),
        state=str(row["state"]) if row.get("state") in STATES else None,
        note=str(row["note"]) if row.get("note") else None,
        updated_at=str(row["updated_at"]) if row.get("updated_at") else None,
        source=str(row.get("source") or "manual"),
    )


def _mineral_tonnes(raw: Any, total: int) -> tuple[tuple[str, int], ...]:
    if not raw:
        return ()
    try:
        split = json.loads(raw)
    except (ValueError, TypeError):
        return ()
    if (
        not isinstance(split, dict)
        or not all(ore and type(count) is int and count > 0 for ore, count in split.items())
        or sum(split.values()) > total
    ):
        return ()
    return tuple(split.items())


def sample_from_row(row: Mapping[str, Any]) -> Sample:
    total = int(row.get("tonnes") or 0)
    return Sample(
        at=str(row["at"]),
        body=str(row["body_name"]),
        latitude=float(row["latitude"]),
        longitude=float(row["longitude"]),
        commodity=str(row["commodity"]) if row.get("commodity") else None,
        tonnes=total,
        ordinal=int(row.get("ordinal") or 0),
        commander_scope=row.get("commander_scope"),
        system_address=row.get("system_address"),
        body_id=row.get("body_id"),
        breakdown=_mineral_tonnes(row.get("mineral_tonnes"), total),
        sortie_interval=_point_interval(row.get("sortie_interval")),
        radius=float(row["radius"]) if row.get("radius") is not None else None,
    )


# --- géométrie sur la sphère du corps -------------------------------------------------------------------------------


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float, radius: float) -> float:
    """La distance au sol entre deux points d'un corps de rayon `radius` (mètres), par la formule de haversine."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlam = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Le cap à suivre du premier point vers le second, en degrés depuis le nord, dans le sens horaire (la boussole
    du jeu)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlam = math.radians(lon2 - lon1)
    x = math.sin(dlam) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlam)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def _coordinate(text: str) -> float | None:
    text = text.strip()
    if not _COORDINATE.match(text):
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def read_coordinates(text: str) -> tuple[tuple[float, float] | None, str | None]:
    """Une latitude et une longitude tapées ou collées, avec la virgule
    ou le point décimal ; entre les deux, une barre (avec ou sans espaces), un point-virgule, des espaces, un tiret
    (entouré d'espaces ou collé), une virgule ; le « − » typographique comme le signe moins du clavier, et les degrés
    (« ° ») ignorés. Chaque coupure possible est essayée, du séparateur le plus sûr au plus ambigu
    (`COORDINATE_SEPARATORS`) : la première qui donne deux nombres dans leurs bornes (latitude de −90 à 90, longitude
    de −180 à 360) l'emporte ; deux lectures différentes au même rang (« 12,5,13 ») sont refusées. Rend la position,
    ou None et la raison du refus (`UNREADABLE`, `AMBIGUOUS` ; None aussi pour un champ vide)."""
    cleaned = str(text or "")
    for sign in MINUS_SIGNS:
        cleaned = cleaned.replace(sign, "-")
    cleaned = re.sub(r"\s+", " ", cleaned.replace("°", "")).strip()
    if not cleaned:
        return None, None
    for separator in COORDINATE_SEPARATORS:
        found: set[tuple[float, float]] = set()
        start = 0
        while (index := cleaned.find(separator, start)) >= 0:
            start = index + 1
            left, right = cleaned[:index], cleaned[index + len(separator) :]
            latitude, longitude = _coordinate(left), _coordinate(right)
            if latitude is None or longitude is None:
                continue  # un tiret en tête est le signe de la latitude, pas un séparateur : sa gauche est vide
            if -90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 360.0:
                found.add((latitude, longitude))
        if len(found) == 1:
            return found.pop(), None
        if len(found) > 1:
            return None, AMBIGUOUS
    return None, UNREADABLE


def parse_coordinates(text: str) -> tuple[float, float] | None:
    """« -36,2150 / 70,6123 », « -36.2150/70.6123 », « -36,2150 70,6123 », « -36.2150 - 70.6123 »,
    « -36.2150, 70.6123 », « 36.2150-70.6123 » : une latitude (−90 à 90) et une longitude (−180 à 360), lues par
    `read_coordinates` ; None pour ce qu'elle refuse."""
    return read_coordinates(text)[0]


def destination_number(name: str | None) -> int | None:
    """Read the site number from a planetary extraction target or its journal token. Return None for an unnumbered
    site or a different target such as a body name.
    """
    if not name or not any(word in str(name).casefold() for word in MINING_DESTINATION_WORDS):
        return None
    match = _NUMBER.search(str(name).strip())
    return int(match.group(1)) if match else None


def first_free_number(spots: Iterable[Spot], limit: int | None = None) -> int:
    """Le plus petit numéro libre sur un corps (1 d'abord), au plus `limit` quand il est connu et que tout est pris."""
    taken = {spot.number for spot in spots if spot.number is not None}
    number = 1
    while number in taken and (limit is None or number < limit):
        number += 1
    return number


# --- les récoltes rangées par emplacement ----------------------------------------------------------------------------


def _radius(samples: Sequence[Sample], default: float | None) -> float | None:
    known = [s.radius for s in samples if s.radius]
    return known[-1] if known else default


def sortie_spot(sortie: Sortie, spots: Sequence[Spot]) -> Spot | None:
    """L'emplacement d'une sortie numérotée : celui qu'elle a trouvé ou créé à sa première récolte s'il est toujours
    là, sinon celui de son numéro sur son corps."""
    if sortie.spot_id is not None:
        found = next((spot for spot in spots if spot.id == sortie.spot_id), None)
        if found is not None:
            return found
    return next((spot for spot in spots if spot.number == sortie.number and spot.body == sortie.body), None)


def sortie_at(
    sorties: Sequence[Sortie], body: str, at: str | None, interval: tuple[str, ...] | None = None
) -> Sortie | None:
    """La sortie numérotée sur ce corps qui couvre cet instant, la plus récente s'il y en a deux."""
    if interval is not None:
        if not interval:
            return None
        return next((s for s in sorties if s.body == body and s.admits_reading(at, interval)), None)
    found = [sortie for sortie in sorties if sortie.body == body and sortie.covers(at)]
    return max(found, key=lambda sortie: sortie.launched_at) if found else None


def within_sortie(latitude: float, longitude: float, spot: Spot, radius: float | None, reach: float) -> bool:
    """Check whether a position is within rig reach of the sortie site. Keep it if distance cannot be measured."""
    if not spot.located or not radius:
        return True
    return distance_m(latitude, longitude, spot.latitude, spot.longitude, radius) <= reach  # type: ignore[arg-type]


def assign(
    spots: Sequence[Spot],
    samples: Sequence[Sample],
    radius: float | None,
    reach: float = GROUND_SPOT_RADIUS_M,
    sorties: Sequence[Sortie] = (),
    sortie_reach: float = RIG_RANGE_M,
) -> tuple[dict[int, list[Sample]], list[list[Sample]]]:
    """Range les récoltes d'un corps : celles d'une sortie numérotée reviennent à son emplacement jusqu'à `sortie_reach`
    mètres de lui, la portée des foreuses (D229, D232) ; les autres, à l'emplacement noté le plus proche à moins de
    `reach` mètres ; le reste se groupe (à moins de `reach` du premier de son groupe), des emplacements à numéroter.
    `radius` : le rayon du corps (sans lui, aucune distance : tout reste à numéroter, sauf les récoltes d'une sortie
    numérotée)."""
    located = [spot for spot in spots if spot.located and spot.id is not None]
    by_spot: dict[int, list[Sample]] = {}
    loose: list[list[Sample]] = []
    for sample in samples:
        sortie = sortie_at(sorties, sample.body, sample.at, sample.sortie_interval)
        owner = sortie_spot(sortie, spots) if sortie is not None else None
        body_radius = sample.radius or radius
        if (
            owner is not None
            and owner.id is not None
            and within_sortie(sample.latitude, sample.longitude, owner, body_radius, sortie_reach)
        ):
            by_spot.setdefault(int(owner.id), []).append(sample)
            continue
        best: tuple[float, int] | None = None
        if body_radius:
            for spot in located:
                gap = distance_m(sample.latitude, sample.longitude, spot.latitude, spot.longitude, body_radius)  # type: ignore[arg-type]
                if gap <= reach and (best is None or gap < best[0]):
                    best = (gap, int(spot.id))  # type: ignore[arg-type]
        if best is not None:
            by_spot.setdefault(best[1], []).append(sample)
            continue
        for group in loose:
            head = group[0]
            if (
                body_radius
                and sample.context == head.context
                and distance_m(sample.latitude, sample.longitude, head.latitude, head.longitude, body_radius) <= reach
            ):
                group.append(sample)
                break
        else:
            loose.append([sample])
    return by_spot, loose


@dataclass(slots=True)
class _Drill:
    """Une position de foreuse : sa première récolte (sa position), l'instant de sa dernière, leur nombre, et jusqu'à
    quand une foreuse y est restée posée (None : elle y est encore)."""

    head: Sample
    collections: list[Sample]
    until: str | None = None

    @property
    def last(self) -> str:
        return self.collections[-1].at


def _drills(
    samples: Sequence[Sample], radius: float | None, separation: float, carried: int
) -> tuple[list[_Drill], list[_Drill]]:
    """Les positions de récolte distinctes (à plus de `separation` mètres l'une de l'autre), dans l'ordre du temps,
    chacune rejointe par les récoltes à `separation` au plus (la plus proche) ; et celles où une foreuse est encore
    posée. Le jeu n'écrit rien quand tu poses ou relèves une foreuse, et le Rhino n'en porte que `carried` : une
    position de plus veut dire qu'une foreuse a été déplacée, celle dont la dernière récolte est la plus ancienne ; une
    récolte revenue à une position quittée l'y remet ; plus de `SORTIE_GAP_MINUTES` sans récolte, une autre sortie : les
    foreuses ont été relevées (D231)."""
    drills: list[_Drill] = []
    posed: list[_Drill] = []
    previous: Sample | None = None
    sortie_gap = timedelta(minutes=SORTIE_GAP_MINUTES)
    for sample in sorted(samples, key=lambda s: (s.at, s.ordinal)):
        body_radius = sample.radius or radius
        if not body_radius:
            continue
        if previous is not None and (
            previous.context != sample.context or parse_timestamp(sample.at) - parse_timestamp(previous.at) > sortie_gap
        ):
            for drill in posed:
                drill.until = drill.last
            posed = []
        previous = sample
        best: tuple[float, _Drill] | None = None
        for drill in posed:
            gap = distance_m(sample.latitude, sample.longitude, drill.head.latitude, drill.head.longitude, body_radius)
            if gap <= separation and (best is None or gap < best[0]):
                best = (gap, drill)
        if best is None:
            drill = _Drill(sample, [sample])
            drills.append(drill)
        else:
            drill = best[1]
            drill.collections.append(sample)
        if drill not in posed:
            drill.until = None
            posed.append(drill)
            if len(posed) > max(1, carried):
                moved = min((d for d in posed if d is not drill), key=lambda d: d.last)
                moved.until = moved.last
                posed.remove(moved)
    if previous is not None:
        for drill in posed:
            drill.until = previous.at
    return drills, posed


def posed_drills(
    samples: Sequence[Sample], radius: float | None, separation: float = DRILL_SEPARATION_M, carried: int = MAX_RIGS
) -> list[tuple[Sample, str]]:
    """Infer rig positions and their latest harvests; the game does not report pickup.

    Live callers exclude harvests through a player-confirmed recovery before calling this function.
    Historical summaries retain the original samples.
    """
    return [(drill.head, drill.last) for drill in _drills(samples, radius, separation, carried)[1]]


def drill_heads(
    samples: Sequence[Sample], radius: float | None, separation: float = DRILL_SEPARATION_M, carried: int = MAX_RIGS
) -> list[Sample]:
    """Les foreuses posées : les positions de récolte distinctes (à plus de `separation` mètres l'une de l'autre),
    chacune à sa première récolte, `carried` au plus (`_drills` : la foreuse déplacée quitte sa position d'avant)."""
    return [head for head, _last in posed_drills(samples, radius, separation, carried)]


def drill_peak(
    samples: Sequence[Sample], radius: float | None, separation: float = DRILL_SEPARATION_M, carried: int = MAX_RIGS
) -> tuple[int, str | None]:
    """Return the largest number of drills working concurrently and when that count was first reached. A drill
    occupies its position from its first harvest until it moves or its sortie ends. Exclude isolated early
    harvests according to SINGLE_HARVEST_MINUTES and cap the result at the carried inventory.
    """
    return _RigHistory(samples, radius, carried, separation=separation).peak()


class _RigHistory:
    """Rig occupations inferred from all harvests at a site before selecting a deposit or mineral."""

    def __init__(
        self,
        samples: Sequence[Sample],
        radius: float | None,
        carried: int,
        sorties: Sequence[Sortie] = (),
        *,
        separation: float = DRILL_SEPARATION_M,
    ):
        self.carried = carried
        self.sessions: list[tuple[list[_Drill], str]] = []
        visits: list[list[Sample]] = []
        previous_time = previous_sortie = None
        gap = timedelta(minutes=SORTIE_GAP_MINUTES)
        for sample in sorted(samples, key=lambda s: (s.at, s.ordinal)):
            if not (sample.radius or radius):
                continue
            moment = parse_timestamp(sample.at)
            owner = sortie_at(sorties, sample.body, sample.at, sample.sortie_interval) if sorties else None
            sortie = (
                (sample.sortie_interval[1] if sample.sortie_interval else owner.active_since(sample.at))
                if owner
                else None
            )
            if (
                previous_time is None
                or moment - previous_time > gap
                or sortie != previous_sortie
                or visits[-1][-1].context != sample.context
            ):
                visits.append([])
            visits[-1].append(sample)
            previous_time, previous_sortie = moment, sortie
        for visit in visits:
            drills, _ = _drills(visit, radius, separation, carried)
            self.sessions.append((drills, visit[-1].at))

    def peak(self, selected: set[str] | None = None) -> tuple[int, str | None]:
        best: tuple[int, str | None] = (0, None)
        for drills, last in self.sessions:
            result = _occupation_peak(drills, last, self.carried, selected)
            if result[0] > best[0]:
                best = result
        return best


def _occupation_peak(
    drills: list[_Drill], last: str, carried: int, selected: set[str] | None
) -> tuple[int, str | None]:
    end = parse_timestamp(last)
    window = timedelta(minutes=SINGLE_HARVEST_MINUTES)
    edges: list[tuple[str, int]] = []
    for drill in drills:
        portions = (
            groupby(drill.collections, lambda sample: sample.key in selected)
            if selected is not None
            else [(True, drill.collections)]
        )
        # Multiple selected portions can meet at the same native timestamp. Merge their
        # closed intervals for this physical rig only, keeping ties between different rigs.
        previous_end: str | None = None
        for included, portion in portions:
            if not included:
                continue
            readings = list(portion)
            start, finish = readings[0].at, readings[-1]
            if len(readings) == 1 and end - parse_timestamp(start) > window:
                continue
            until = (drill.until or finish.at) if finish is drill.collections[-1] else finish.at
            if previous_end is not None and start <= previous_end:
                edges[-1] = (max(previous_end, until), 1)
            else:
                edges.extend(((start, -1), (until, 1)))
            previous_end = edges[-1][0]
    cap = max(1, carried)
    busy = peak = 0
    reached: str | None = None
    for at, step in sorted(edges):
        busy -= step
        if min(busy, cap) > peak:
            peak, reached = min(busy, cap), at
    return peak, reached


def drill_count(
    samples: Sequence[Sample], radius: float | None, separation: float = DRILL_SEPARATION_M, carried: int = MAX_RIGS
) -> int:
    """Les foreuses au travail en même temps, au plus (`drill_peak`, D231)."""
    return drill_peak(samples, radius, separation, carried)[0]


def harvest_summary(
    samples: Sequence[Sample], radius: float | None, carried: int = MAX_RIGS, *, history: _RigHistory | None = None
) -> dict[str, Any]:
    """Ce que tes récoltes disent d'un emplacement ou d'un gisement : leur nombre, les tonnes, les minerais (tonnes par
    minerai, le plus récolté d'abord), les foreuses au travail en même temps et l'instant où elles l'ont été pour la
    première fois (`drill_peak` : `drills`, `drills_at`), la dernière."""
    tonnes: dict[str, int] = {}
    for sample in samples:
        for ore, count in sample.minerals:
            tonnes[ore] = tonnes.get(ore, 0) + count
    drills, drills_at = (
        history.peak({s.key for s in samples}) if history is not None else drill_peak(samples, radius, carried=carried)
    )
    return {
        "harvests": len(samples),
        "tonnes": sum(max(sample.tonnes, 0) for sample in samples),
        "commodities": sorted(tonnes.items(), key=lambda item: (-item[1], item[0])),
        "drills": drills,
        "drills_at": drills_at,
        "last": max((sample.at for sample in samples), default=None),
    }


def centroid(samples: Sequence[Sample]) -> tuple[float, float]:
    """Le milieu d'un groupe de récoltes proches (la moyenne suffit à quelques centaines de mètres)."""
    return (
        sum(sample.latitude for sample in samples) / len(samples),
        sum(sample.longitude for sample in samples) / len(samples),
    )


# --- les gisements d'un emplacement (D229) ---------------------------------------------------------------------------


def _fits(samples: Sequence[Sample], radius: float | None, reach: float) -> bool:
    """Toutes ces récoltes tiennent-elles à `reach` mètres au plus de leur centre ?"""
    latitude, longitude = centroid(samples)
    return all(
        distance_m(s.latitude, s.longitude, latitude, longitude, s.radius or radius) <= reach  # type: ignore[arg-type]
        for s in samples
        if s.radius or radius
    )


def harvest_deposits(
    samples: Sequence[Sample], radius: float | None, reach: float = DEPOSIT_RADIUS_M
) -> list[list[Sample]]:
    """Assign harvests in chronological order to the nearest deposit centre within reach, starting a deposit
    otherwise. Merge two groups when every harvest is within reach of their shared centre. Return deposits by
    first harvest. Without a body radius the distance is unknown and the harvests remain in one group.
    """
    groups: list[list[Sample]] = []
    for sample in sorted(samples, key=lambda s: (s.at, s.ordinal)):
        body_radius = sample.radius or radius
        best: tuple[float, list[Sample]] | None = None
        for group in groups:
            if sample.context != group[0].context:
                continue
            if not body_radius:
                best = (0.0, group)
                break
            latitude, longitude = centroid(group)
            gap = distance_m(sample.latitude, sample.longitude, latitude, longitude, body_radius)
            if gap <= reach and (best is None or gap < best[0]):
                best = (gap, group)
        if best is not None:
            best[1].append(sample)
        else:
            groups.append([sample])
    while len(groups) > 1:
        pairs = []
        for i, first in enumerate(groups):
            for j in range(i + 1, len(groups)):
                if first[0].context != groups[j][0].context:
                    continue
                body_radius = first[0].radius or radius
                a, b = centroid(first), centroid(groups[j])
                gap = distance_m(a[0], a[1], b[0], b[1], body_radius) if body_radius else 0.0
                pairs.append((gap, i, j))
        for _gap, i, j in sorted(pairs):
            union = sorted([*groups[i], *groups[j]], key=lambda s: (s.at, s.ordinal))
            if _fits(union, radius, reach):
                groups[i] = union
                del groups[j]
                break
        else:
            break
    return sorted(groups, key=lambda group: group[0].at)


def deposit_letter(index: int) -> str:
    """A, B… Z, puis AA, AB…"""
    if index < 26:
        return chr(ord("A") + index)
    return deposit_letter(index // 26 - 1) + chr(ord("A") + index % 26)


def letter_index(letter: str | None) -> int:
    """L'inverse de `deposit_letter` : « A » → 0, « Z » → 25, « AA » → 26 ; -1 pour ce qui n'est pas une lettre."""
    value = 0
    for char in str(letter or ""):
        if not "A" <= char <= "Z":
            return -1
        value = value * 26 + ord(char) - ord("A") + 1
    return value - 1


def _same_ore(noted: str | None, harvested: str | None) -> bool:
    """Different known minerals designate different deposits, even at nearby positions."""
    return not noted or not harvested or noted.casefold() == harvested.casefold()


def deposit_anchor(deposit: GroundDeposit) -> str:
    """Identify the recorded deposit to which its persistent letter belongs."""
    return f"deposit:{deposit.id}:{deposit.created_at or ''}"


def _deposit_entry(deposit: GroundDeposit) -> dict[str, Any]:
    return {
        "kind": CAPTURE if deposit.to_qualify else deposit.source,
        "letter": None,
        "deposit": deposit,
        "latitude": deposit.latitude,
        "longitude": deposit.longitude,
        "commodity": deposit.commodity,
        "harvest": None,
        "samples": [],
        "state": deposit.state,
        "note": deposit.note,
        "updated_at": deposit.updated_at or deposit.created_at,
        "first_at": deposit.created_at or "",
        "proposal": None,
        "key": f"deposit:{deposit.id}",
        # ce que sa lettre désigne en base (D232) : le gisement noté (son identifiant, que SQLite redonne après un
        # retrait, et l'instant de sa création), puis les récoltes qui s'y ajoutent
        "anchors": [deposit_anchor(deposit)],
        "fresh": False,
    }


def _deposit_entries(
    samples: Sequence[Sample],
    deposits: Sequence[GroundDeposit],
    radius: float | None,
    reach: float,
    carried: int,
    history: _RigHistory,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Les gisements d'un emplacement, sans leurs lettres : ceux que tu as notés et ceux de tes récoltes (un gisement de
    tes récoltes à `reach` mètres au plus d'un gisement noté du même minerai est celui-là : ses récoltes s'y ajoutent) ;
    puis les captures à qualifier."""
    entries = [_deposit_entry(deposit) for deposit in deposits if not deposit.to_qualify]
    for group in harvest_deposits(samples, radius, reach):
        summary = harvest_summary(group, radius, carried, history=history)
        latitude, longitude = centroid(group)
        body_radius = group[0].radius or radius
        # Tonnage is evidence of extraction, not a way to resolve competing deposit identities.
        ores = {sample.commodity for sample in group}
        ore = next(iter(ores)) if len(ores) == 1 else None
        best: tuple[float, dict[str, Any]] | None = None
        if body_radius:
            for entry in entries:
                if (
                    ore is None
                    or entry["deposit"] is None
                    or entry["deposit"].capture_separate
                    or entry["harvest"] is not None
                    or not _same_ore(entry["commodity"], ore)
                ):
                    continue
                gap = distance_m(latitude, longitude, entry["latitude"], entry["longitude"], body_radius)
                if gap <= reach and (best is None or gap < best[0]):
                    best = (gap, entry)
        if best is not None:
            noted = best[1]
            noted["harvest"], noted["samples"] = summary, group
            noted["updated_at"] = max(filter(None, (noted["updated_at"], summary["last"])), default=None)
            noted["first_at"] = min(filter(None, (noted["first_at"], group[0].at)))
            noted["anchors"].append(f"harvest:{group[0].key}")
            continue
        entries.append(
            {
                "kind": HARVEST,
                "letter": None,
                "deposit": None,
                "latitude": latitude,
                "longitude": longitude,
                "commodity": ore,
                "harvest": summary,
                "samples": group,
                "state": None,
                "note": None,
                "updated_at": summary["last"],
                "first_at": group[0].at,
                "proposal": None,
                "key": f"harvest:{group[0].key}",
                "anchors": [f"harvest:{group[0].key}"],
                "fresh": False,
            }
        )
    captures = [_deposit_entry(deposit) for deposit in deposits if deposit.to_qualify]
    return entries, captures


def give_letters(entries: Sequence[dict[str, Any]], letters: Sequence[Letter]) -> None:
    """Les lettres des gisements d'un emplacement (D232 ; `letters` : celles que la base garde pour lui). Une lettre
    donnée reste celle de son gisement (la plus ancienne quand deux gisements n'en font plus qu'un) ; un gisement qui
    n'en a pas encore prend la lettre libre suivante de son emplacement, dans l'ordre où tu les as vus (`fresh` : à
    garder en base, `repo.freeze_ground_letters`) ; la lettre d'un gisement retiré n'est jamais redonnée : la suivante
    vient après la plus haute jamais donnée."""
    given = {letter.anchor: letter for letter in letters}
    claims = sorted(
        (given[anchor].given_at, letter_index(given[anchor].letter), index)
        for index, entry in enumerate(entries)
        for anchor in entry["anchors"]
        if anchor in given
    )
    taken: set[int] = set()
    for _at, number, index in claims:
        entry = entries[index]
        if entry["letter"] is None and number >= 0 and number not in taken:
            entry["letter"] = deposit_letter(number)
            taken.add(number)
    following = max((letter_index(letter.letter) for letter in letters), default=-1) + 1
    for entry in sorted((e for e in entries if e["letter"] is None), key=lambda e: (e["first_at"], e["key"])):
        entry["letter"] = deposit_letter(following)
        entry["fresh"] = True
        following += 1


def _finish(
    entries: list[dict[str, Any]], captures: list[dict[str, Any]], radius: float | None, reach: float
) -> list[dict[str, Any]]:
    """Les gisements dans l'ordre de leurs lettres, et en tête les captures à qualifier, chacune avec la mise à jour
    qu'elle propose (`capture_proposal`)."""
    entries.sort(key=lambda entry: (letter_index(entry["letter"]), entry["first_at"], entry["key"]))
    for capture in captures:
        capture["proposal"] = capture_proposal(capture, entries, capture["deposit"].radius or radius, reach)
        capture["association"] = capture_association(capture, entries, capture["deposit"].radius or radius, reach)
        if capture["association"] is not None:
            capture["kind"] = MATCHED_CAPTURE
            capture["commodity"] = capture["association"]["commodity"]
    captures.sort(key=lambda entry: (entry["first_at"], entry["key"]))
    return [*captures, *entries]


def deposit_children(
    samples: Sequence[Sample],
    deposits: Sequence[GroundDeposit],
    radius: float | None,
    reach: float = DEPOSIT_RADIUS_M,
    carried: int = MAX_RIGS,
    letters: Sequence[Letter] = (),
    *,
    history: _RigHistory | None = None,
) -> list[dict[str, Any]]:
    """Les gisements d'un emplacement, une ligne chacun sous la sienne (D229) : les captures à qualifier en tête, puis
    les gisements de tes récoltes et ceux que tu as notés, dans l'ordre de leurs lettres (`give_letters` : une lettre
    donnée ne change plus, D232). Un gisement de tes récoltes à `reach` mètres au plus d'un gisement noté du même
    minerai est celui-là : ses récoltes s'y ajoutent. Une capture à `reach` au plus d'un gisement connu propose de le
    mettre à jour (`capture_proposal`)."""
    entries, captures = _deposit_entries(
        samples, deposits, radius, reach, carried, history or _RigHistory(samples, radius, carried)
    )
    give_letters(entries, letters)
    return _finish(entries, captures, radius, reach)


def capture_proposal(
    capture: Mapping[str, Any], entries: Sequence[Mapping[str, Any]], radius: float | None, reach: float
) -> dict[str, Any] | None:
    """Ce qu'Emerit propose d'une capture à `reach` mètres au plus d'un gisement connu, le plus proche (D229) : un
    gisement noté prend sa position (`UPDATE`) ; un gisement de tes récoltes, dont la position est déjà précise, est
    « le même » (`SAME`, la capture s'efface). None loin de tout gisement : une ligne à qualifier."""
    nearby = _capture_neighbors(capture, entries, radius, reach)
    if not nearby:
        return None
    gap, entry = min(nearby, key=lambda pair: pair[0])
    target = entry.get("deposit")
    ores = {sample.commodity for sample in entry.get("samples") or []}
    return {
        "kind": UPDATE if target is not None else SAME,
        "letter": entry.get("letter"),
        "distance": gap,
        "deposit_id": getattr(target, "id", None),
        "commodity": entry.get("commodity"),
        "commodities": [commodity for commodity, _tonnes in (entry.get("harvest") or {}).get("commodities") or []],
        "ambiguous": len(nearby) > 1 or bool(ores and (len(ores) != 1 or None in ores or "" in ores)),
    }


def is_capture(child: Mapping[str, Any]) -> bool:
    """Both unresolved and matched screenshots remain observations rather than physical deposits."""
    return child.get("kind") in (CAPTURE, MATCHED_CAPTURE)


def _positioned(entry: Mapping[str, Any]) -> bool:
    lat, lon = entry.get("latitude"), entry.get("longitude")
    return (
        isinstance(lat, int | float)
        and isinstance(lon, int | float)
        and math.isfinite(lat)
        and math.isfinite(lon)
        and -90 <= lat <= 90
        and -180 <= lon <= 180
    )


def _capture_neighbors(
    capture: Mapping[str, Any], entries: Sequence[Mapping[str, Any]], radius: float | None, reach: float
) -> list[tuple[float, Mapping[str, Any]]]:
    """Reject unusable positions before either proposing or accepting a match."""
    if radius is None or not math.isfinite(radius) or radius <= 0 or not math.isfinite(reach) or reach < 0:
        return []
    if not _positioned(capture) or any(not _positioned(entry) for entry in entries):
        return []
    nearby = [
        (distance_m(capture["latitude"], capture["longitude"], entry["latitude"], entry["longitude"], radius), entry)
        for entry in entries
    ]
    return [
        (gap, entry) for gap, entry in nearby if gap <= reach or math.isclose(gap, reach, abs_tol=1e-7, rel_tol=1e-12)
    ]


def capture_association(
    capture: Mapping[str, Any], entries: Sequence[Mapping[str, Any]], radius: float | None, reach: float
) -> dict[str, Any] | None:
    """Link a screenshot to unique, positioned, single-ore harvests without changing either observation."""
    deposit = capture.get("deposit")
    if deposit is None or deposit.source != SCREENSHOT or deposit.capture_separate:
        return None
    nearby = _capture_neighbors(capture, entries, radius, reach)
    if len(nearby) != 1:
        return None
    gap, entry = nearby[0]
    target = entry.get("deposit")
    if target is not None and target.body != deposit.body:
        return None
    samples = entry.get("samples") or []
    ores = {sample.commodity for sample in samples}
    if not samples or None in ores or "" in ores or len(ores) != 1:
        return None
    if any(
        sample.body != deposit.body or not _positioned({"latitude": sample.latitude, "longitude": sample.longitude})
        for sample in samples
    ):
        return None
    commodity = next(iter(ores))
    if entry.get("commodity") != commodity:
        return None
    return {"key": entry["key"], "letter": entry["letter"], "commodity": commodity, "distance": gap}


def deposit_home(
    deposit: GroundDeposit,
    spots: Sequence[Spot],
    sorties: Sequence[Sortie],
    radius: float | None,
    reach: float = GROUND_SPOT_RADIUS_M,
    sortie_reach: float = RIG_RANGE_M,
) -> int | None:
    """L'emplacement d'un gisement noté sans emplacement fixé (une capture à qualifier, un gisement noté loin de tout
    emplacement, « Noter ici ») : celui de la sortie numérotée qui le couvre, à `sortie_reach` mètres au plus de lui (la
    portée des foreuses, D232) ; sinon l'emplacement situé le plus proche à `reach` mètres au plus ; None sinon (il va
    sous un emplacement « à numéroter »)."""
    sortie = sortie_at(sorties, deposit.body, deposit.created_at, deposit.sortie_interval)
    owner = sortie_spot(sortie, spots) if sortie is not None else None
    body_radius = deposit.radius or radius
    if (
        owner is not None
        and owner.id is not None
        and within_sortie(deposit.latitude, deposit.longitude, owner, body_radius, sortie_reach)
    ):
        return int(owner.id)
    if not body_radius:
        return None
    best: tuple[float, int] | None = None
    for spot in spots:
        if not spot.located or spot.id is None:
            continue
        gap = distance_m(deposit.latitude, deposit.longitude, spot.latitude, spot.longitude, body_radius)  # type: ignore[arg-type]
        if gap <= reach and (best is None or gap < best[0]):
            best = (gap, int(spot.id))
    return best[1] if best is not None else None


def survey_radius(
    samples: Sequence[Sample], deposits: Sequence[GroundDeposit], default: float | None = None
) -> float | None:
    """Use the same body radius for mapping deposits and counting rigs at their harvest positions."""
    return _radius(samples, default) or next((d.radius for d in deposits if d.radius), None)


def body_rows(
    spots: Sequence[Spot],
    samples: Sequence[Sample],
    *,
    radius: float | None = None,
    reach: float = GROUND_SPOT_RADIUS_M,
    deposits: Sequence[GroundDeposit] = (),
    sorties: Sequence[Sortie] = (),
    deposit_reach: float = DEPOSIT_RADIUS_M,
    carried: int = MAX_RIGS,
    sortie_reach: float = RIG_RANGE_M,
    letters: Sequence[Letter] = (),
) -> list[dict[str, Any]]:
    """Les lignes du tableau d'un corps : les emplacements notés (numérotés d'abord, dans l'ordre), puis les groupes de
    récoltes loin de tout emplacement noté (« à numéroter », à la position de leur milieu). Chaque ligne : `spot` (None
    pour un groupe), `number`, `latitude`, `longitude`, `deposits` (les minerais notés, sinon ceux que tu y as
    récoltés), `state`, `note`, `harvest` (le résumé des récoltes), `updated_at` ; et (D229) `children`, ses gisements
    (`deposit_children`), `key`, ce qui la désigne d'un affichage à l'autre ; (D232) `home`, ce qui porte les lettres de
    ses gisements (`letters`, celles que la base garde pour ce corps : un emplacement a les siennes, les groupes à
    numéroter un seul jeu). Les récoltes et les gisements d'une sortie numérotée vont à son emplacement jusqu'à
    `sortie_reach` mètres de lui ; un gisement noté sans emplacement fixé va à celui de sa sortie numérotée, sinon au
    plus proche à `reach` mètres au plus, sinon sous un emplacement « à numéroter » (comme les récoltes isolées)."""
    body_radius = survey_radius(samples, deposits, radius)
    by_spot, loose = assign(spots, samples, body_radius, reach, sorties, sortie_reach)
    known = {int(spot.id) for spot in spots if spot.id is not None}
    homes: dict[int, list[GroundDeposit]] = {}
    homeless: list[GroundDeposit] = []
    for deposit in deposits:
        home = deposit.spot_id if deposit.spot_id in known else None
        if home is None:
            home = deposit_home(deposit, spots, sorties, body_radius, reach, sortie_reach)
        if home is None:
            homeless.append(deposit)
        else:
            homes.setdefault(home, []).append(deposit)
    rows: list[dict[str, Any]] = []
    ordered = sorted(spots, key=lambda spot: (spot.number is None, spot.number or 0, spot.id or 0))
    for spot in ordered:
        mine = by_spot.get(int(spot.id), []) if spot.id is not None else []
        history = _RigHistory(mine, body_radius, carried, sorties)
        summary = harvest_summary(mine, body_radius, carried, history=history)
        noted = homes.get(int(spot.id), []) if spot.id is not None else []
        home = spot_home(spot.id) if spot.id is not None else None
        rows.append(
            {
                "spot": spot,
                "number": spot.number,
                "latitude": spot.latitude,
                "longitude": spot.longitude,
                # les minerais notés ; sans eux, ceux que tu y as récoltés (un emplacement créé à ta sortie, D229)
                "deposits": list(spot.deposits)
                or [Deposit(commodity) for commodity, _tonnes in summary["commodities"]],
                "state": spot.state,
                "note": spot.note,
                "harvest": summary,
                "updated_at": max(filter(None, (spot.updated_at, *(s.at for s in mine))), default=None),
                "children": deposit_children(
                    mine,
                    noted,
                    body_radius,
                    deposit_reach,
                    carried,
                    [letter for letter in letters if letter.home == home] if home else (),
                    history=history,
                ),
                "key": f"spot:{spot.id}",
                "home": home,
            }
        )
    # les groupes à numéroter : tes récoltes isolées, et les gisements notés loin de tout emplacement (une capture prise
    # hors sortie numérotée), rangés comme elles (à `reach` du premier de leur groupe)
    groups: list[tuple[list[Sample], list[GroundDeposit]]] = [(group, []) for group in loose]
    for deposit in homeless:
        here_radius = deposit.radius or body_radius
        for group, kept in groups:
            head = (group[0].latitude, group[0].longitude) if group else (kept[0].latitude, kept[0].longitude)
            if here_radius and distance_m(deposit.latitude, deposit.longitude, head[0], head[1], here_radius) <= reach:
                kept.append(deposit)
                break
        else:
            groups.append(([], [deposit]))
    # leurs gisements prennent leurs lettres ensemble : un seul jeu pour tous les groupes à numéroter du corps (D232)
    built = []
    for group, kept in groups:
        history = _RigHistory(group, body_radius, carried, sorties)
        entries, captures = _deposit_entries(group, kept, body_radius, deposit_reach, carried, history)
        built.append((group, kept, entries, captures, history))
    give_letters(
        [entry for _group, _kept, entries, _captures, _history in built for entry in entries],
        [letter for letter in letters if letter.home == LOOSE_HOME],
    )
    for group, kept, entries, captures, history in built:
        latitude, longitude = centroid(group) if group else (kept[0].latitude, kept[0].longitude)
        summary = harvest_summary(group, body_radius, carried, history=history)
        last = max(filter(None, (summary["last"], *(d.updated_at or d.created_at for d in kept))), default=None)
        rows.append(
            {
                "spot": None,
                "number": None,
                "latitude": latitude,
                "longitude": longitude,
                # les minerais récoltés ici, ce que tu n'as pas encore noté
                "deposits": [Deposit(commodity) for commodity, _tonnes in summary["commodities"]],
                "state": None,
                "note": None,
                "harvest": summary,
                "updated_at": last,
                "children": _finish(entries, captures, body_radius, deposit_reach),
                "key": f"loose:{group[0].key}" if group else f"loose:deposit:{kept[0].id}",
                "home": LOOSE_HOME,
            }
        )
    return rows


def working_rigs_by_commodity(
    rows: Iterable[Mapping[str, Any]], radius: float | None, carried: int, sorties: Sequence[Sortie] = ()
) -> dict[str, int]:
    """Peak simultaneous rigs for one ore at one available extraction site."""
    best: dict[str, int] = {}
    for row in rows:
        if row["state"] in STATES:
            continue
        harvests: list[Sample] = []
        eligible: dict[str, set[str]] = {}
        for child in row["children"]:
            if is_capture(child):
                continue
            for sample in child.get("samples") or ():
                harvests.append(sample)
                if child["state"] not in STATES and sample.commodity and sample.tonnes > 0:
                    eligible.setdefault(sample.commodity, set()).add(sample.key)
        history = _RigHistory(harvests, radius, carried, sorties)
        for ore, times in eligible.items():
            count, _ = history.peak(times)
            if count > best.get(ore, 0):
                best[ore] = count
    return best


def seen_commodities(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """Les minerais vus sur un corps d'après les lignes de son tableau (D229) : récoltés, notés à un emplacement,
    notés au scanner ou qualifiés d'une capture."""
    seen: set[str] = set()
    for row in rows:
        seen.update(commodity for commodity, _tonnes in (row.get("harvest") or {}).get("commodities") or [])
        spot = row.get("spot")
        seen.update(deposit.commodity for deposit in getattr(spot, "deposits", None) or [])
        for child in row.get("children") or []:
            if child.get("commodity"):
                seen.add(str(child["commodity"]))
    return seen


# --- la portée des foreuses, en direct (D229) ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RigRange:
    """La portée de tes foreuses (D229) : les foreuses que ta sortie a situées (à leur première récolte), la distance de
    toi à la plus lointaine, son niveau (None ; « warn » au-delà de `warn_m` ; « alert » au-delà de `alert_m`), le
    plafond au-delà duquel une foreuse s'autodétruit, et leurs positions (latitude, longitude) ; l'instant de la
    dernière récolte de la plus lointaine (D232 : relevée, le jeu ne l'écrit pas ; son âge te laisse juger)."""

    rigs: int
    farthest_m: float
    level: str | None
    range_m: float
    warn_m: float
    alert_m: float
    positions: tuple[tuple[float, float], ...] = ()
    farthest_last: str | None = None


def rig_range(
    heads: Sequence[Sample],
    latitude: float,
    longitude: float,
    radius: float | None,
    rhino: Any,
    lasts: Sequence[str | None] | None = None,
) -> RigRange | None:
    """Measure distances to inferred rig positions using the configured Rhino range limits.

    Deployment and pickup are not journaled. Callers provide only observations after any confirmed
    recovery; an unharvested rig has no known position. Return None without positions or a body radius.
    """
    known = [(index, head) for index, head in enumerate(heads) if head.radius or radius]
    gaps = [
        distance_m(latitude, longitude, head.latitude, head.longitude, head.radius or radius)  # type: ignore[arg-type]
        for _index, head in known
    ]
    if not gaps:
        return None
    far = max(range(len(gaps)), key=gaps.__getitem__)
    farthest = gaps[far]
    last = lasts[known[far][0]] if lasts is not None and known[far][0] < len(lasts) else None
    return RigRange(
        rigs=len(gaps),
        farthest_m=farthest,
        level=rhino.rig_level(farthest),
        range_m=float(rhino.rig_range_m),
        warn_m=float(rhino.rig_warn_m),
        alert_m=float(rhino.rig_alert_m),
        positions=tuple((head.latitude, head.longitude) for _index, head in known),
        farthest_last=str(last) if last else None,
    )


def beyond_rigs(
    latitude: float, longitude: float, references: Sequence[tuple[float, float]], radius: float | None, range_m: float
) -> float | None:
    """La plus grande distance d'un point à tes foreuses (sans foreuse située, à ta position : `references`) quand elle
    passe le plafond `range_m` : y aller en les laissant les détruirait. None en deçà, ou sans rayon."""
    if not radius or not references:
        return None
    farthest = max(distance_m(latitude, longitude, lat, lon, radius) for lat, lon in references)
    return farthest if farthest > range_m else None


def nearest(
    rows: Sequence[Mapping[str, Any]], latitude: float, longitude: float, radius: float
) -> tuple[Mapping[str, Any], float] | None:
    """La ligne située la plus proche d'une position, et sa distance en mètres ; None sans ligne située."""
    best: tuple[Mapping[str, Any], float] | None = None
    for row in rows:
        if row.get("latitude") is None or row.get("longitude") is None:
            continue
        gap = distance_m(latitude, longitude, float(row["latitude"]), float(row["longitude"]), radius)
        if best is None or gap < best[1]:
            best = (row, gap)
    return best
