# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le guidage au sol vers un point GPS, sans fenêtre.

Un itinéraire : des étapes dans ton ordre (un emplacement noté, un groupe de récoltes à numéroter, un point tapé), une
étape en cours, celles déjà atteintes gardées en tête. Un guidage simple est un itinéraire d'une étape. À chaque
lecture de `Status.json` : la distance, le cap à suivre, ton cap, le virage signé, la flèche, ta vitesse et la durée ; à
l'arrivée, l'étape est marquée atteinte et le guidage passe seul à la suivante non atteinte. « Optimiser l'ordre »
propose le plus court (le plus proche d'abord, puis des échanges de deux tronçons) et
garde l'ordre d'avant pour « Annuler ». Rien de Qt ici : la fenêtre compose les mots (`app/guide_qt.py`).

La boussole du jeu compte le cap en degrés depuis le nord, dans le sens horaire, comme `ground.bearing_deg` ; le
virage est l'écart signé entre le cap vers le but et le tien (négatif : à gauche)."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from emerit import ground
from emerit.journal.status import SurfaceStatus

ROUTE_META_KEY = "ground:route"  # l'itinéraire mémorisé : il survit à un changement d'écran, de corps, au redémarrage
ROUTE_VERSION = 1
# Use the centre of a site or entered waypoint and the rig position for a harvest group.
ARRIVAL_SPOT_M = 100.0
ARRIVAL_HARVEST_M = 30.0
ALIGNED_DEG = 5.0  # dans l'axe : « droit devant », la flèche en vert
TURN_AROUND_DEG = 150.0  # au-delà : « demi-tour »
# la flèche, relative à ton cap : huit secteurs de 45°, droit devant d'abord, dans le sens horaire
ARROWS = ("↑", "↗", "→", "↘", "↓", "↙", "←", "↖")
NO_HEADING = "•"  # sans cap lu (à pied immobile, lecture partielle) : la distance et le cap à suivre seuls
MIN_SPEED = 1.0  # m/s : en deçà, tu es arrêté, aucune durée
MAX_GAP = 10.0  # s : deux lectures plus espacées ne disent plus ta vitesse, ni une dernière lecture plus ancienne
ETA_FROM_M = 200.0  # la durée ne se dit qu'au-delà
STALE_SECONDS = 60.0  # une lecture plus ancienne se montre grisée, avec son âge ; elle ne fait plus arriver
ARRIVAL_SHOW_SECONDS = 5.0  # « Arrivé : … » reste ce temps avant le guidage vers l'étape suivante
TRAIL_SECONDS = 15.0  # les lectures gardées pour ta vitesse
TWO_OPT_LIMIT = 60  # au-delà de ce nombre d'étapes sur un corps, l'ordre optimisé s'en tient au plus proche d'abord
SAME_PLACE_DEG = 0.00015  # à la quatrième décimale près, arrondi compris (une quinzaine de mètres) : le même point
# un emplacement noté, un groupe de récoltes à numéroter, des coordonnées tapées, un gisement d'un emplacement (D229)
KINDS = ("spot", "harvest", "point", "deposit")

# les états du guidage (`GuideView.state`), ceux de la section 3 de la spécification
OFF = "off"  # sans but : la barre est absente, la mini-boussole fermée
ON_WAY = "on_way"  # en route, à l'arrêt, dans l'axe, sans cap lu : la direction vers l'étape en cours
ARRIVED = "arrived"  # une étape vient d'être atteinte, d'autres restent : « Arrivé : … — étape 3/5 : … », 5 s
FINISHED = "finished"  # la dernière étape atteinte : « Arrivé : … — itinéraire fini », jusqu'à ✕ ou un autre but
ELSEWHERE = "elsewhere"  # pas sur le corps de l'étape : le guidage reprend quand tu y es
UNKNOWN = "unknown"  # ta position n'est pas lue

Deposit = str  # un minerai d'un emplacement : son symbole ou son nom (ni taille, D242, ni nombre, décision 52)


# --- l'étape et l'itinéraire ------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Step:
    """Une étape : un point d'un corps (son nom, celui du système quand il est connu), sa latitude, sa longitude ; sa
    nature (`spot`, un emplacement noté, son identifiant et son numéro ; `harvest`, un groupe de récoltes à numéroter ;
    `point`, des coordonnées tapées ; `deposit`, un gisement d'un emplacement, le numéro de l'emplacement et sa lettre
    dans `label`, D229) ; ses minerais au moment où elle a été ajoutée, le rayon du corps quand il est connu ; `key`,
    son identifiant dans l'itinéraire (0 : un point pas encore ajouté) ; atteinte ou non, et à quelle distance."""

    body: str
    latitude: float
    longitude: float
    kind: str = "point"
    system_address: int | None = None
    system: str | None = None
    spot_id: int | None = None
    number: int | None = None
    deposits: tuple[Deposit, ...] = ()
    radius: float | None = None
    key: int = 0
    reached: bool = False
    arrived_m: float | None = None
    label: str | None = None

    @property
    def arrival_m(self) -> float:
        """Le rayon d'arrivée : 30 m d'une récolte ou d'un gisement (un point précis), 100 m d'un emplacement ou d'un
        point tapé."""
        return ARRIVAL_HARVEST_M if self.kind in ("harvest", "deposit") else ARRIVAL_SPOT_M

    def same_place(self, other: Step) -> bool:
        """Match route identity without lending a known system to a point with an unknown system."""
        if self.system_address != other.system_address:
            return False
        if self.spot_id is not None and other.spot_id is not None:
            return self.spot_id == other.spot_id
        return (
            same_body(self.body, other.body)
            and abs(self.latitude - other.latitude) <= SAME_PLACE_DEG
            and abs(self.longitude - other.longitude) <= SAME_PLACE_DEG
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "body": self.body,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "kind": self.kind,
            "system_address": self.system_address,
            "system": self.system,
            "spot_id": self.spot_id,
            "number": self.number,
            "deposits": list(self.deposits),
            "radius": self.radius,
            "reached": self.reached,
            "arrived_m": self.arrived_m,
            "label": self.label,
        }


def _integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _real(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(float(value)):
        return None
    return float(value)


def _deposits(value: Any) -> tuple[Deposit, ...]:
    """Les minerais d'une étape mémorisée : leurs noms ; une étape d'avant la décision 52 les garde en listes (le nom,
    le nombre de gisements, avant D242 la taille) : seul le nom se lit."""
    out: list[Deposit] = []
    for entry in value if isinstance(value, list | tuple) else ():
        name = entry[0] if isinstance(entry, list | tuple) and entry else entry
        if isinstance(name, str) and name:
            out.append(name)
    return tuple(out)


def step_from_dict(data: Any) -> Step | None:
    """Une étape mémorisée ; None pour ce qui n'en est pas une (un but perdu vaut mieux qu'un faux)."""
    if not isinstance(data, Mapping):
        return None
    latitude, longitude = _real(data.get("latitude")), _real(data.get("longitude"))
    body = data.get("body")
    if latitude is None or longitude is None or not isinstance(body, str) or not body:
        return None
    if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 360.0:
        return None
    kind = data.get("kind") if data.get("kind") in KINDS else "point"
    system = data.get("system")
    return Step(
        body=body,
        latitude=latitude,
        longitude=longitude,
        kind=str(kind),
        system_address=_integer(data.get("system_address")),
        system=system if isinstance(system, str) and system else None,
        spot_id=_integer(data.get("spot_id")),
        number=_integer(data.get("number")),
        deposits=_deposits(data.get("deposits")),
        radius=_real(data.get("radius")),
        key=_integer(data.get("key")) or 0,
        reached=data.get("reached") is True,
        arrived_m=_real(data.get("arrived_m")),
        label=str(data["label"]) if isinstance(data.get("label"), str) and data["label"] else None,
    )


def point(
    body: str,
    latitude: float,
    longitude: float,
    *,
    kind: str = "point",
    system_address: int | None = None,
    system: str | None = None,
    spot_id: int | None = None,
    number: int | None = None,
    deposits: Iterable[Any] = (),
    radius: float | None = None,
    label: str | None = None,
) -> Step:
    """Un but à proposer (« Y aller », « + Ajouter à l'itinéraire ») : une étape pas encore dans l'itinéraire. Les
    minerais, en `ground.Deposit` ou par leur symbole ou leur nom."""
    rows: list[Deposit] = []
    for deposit in deposits:
        if isinstance(deposit, ground.Deposit):
            rows.append(deposit.commodity)
        else:
            rows.extend(_deposits([deposit]))
    return Step(
        body=str(body),
        latitude=float(latitude),
        longitude=float(longitude),
        kind=kind if kind in KINDS else "point",
        system_address=system_address,
        system=system or None,
        spot_id=spot_id,
        number=number,
        deposits=tuple(rows),
        radius=float(radius) if radius else None,
        label=label or None,
    )


@dataclass(frozen=True, slots=True)
class Route:
    """L'itinéraire : ses étapes dans ton ordre (celles atteintes en tête, dans l'ordre de leur arrivée), la clé de
    l'étape en cours (None : pas de guidage), celle qui l'était quand tu as arrêté (« Reprendre »), la prochaine clé.
    `undo` et `gain` ne se mémorisent pas : l'ordre d'avant le dernier « Optimiser l'ordre » (les clés, l'étape en
    cours) et les longueurs d'après et d'avant (en mètres, None sans rayon connu), jusqu'au changement suivant."""

    steps: tuple[Step, ...] = ()
    current: int | None = None
    paused: int | None = None
    next_key: int = 1
    undo: tuple[tuple[int, ...], int | None] | None = field(default=None, compare=False)
    gain: tuple[float, float] | None = field(default=None, compare=False)

    def index_of(self, key: int | None) -> int | None:
        for index, step in enumerate(self.steps):
            if step.key == key:
                return index
        return None

    def get(self, key: int | None) -> Step | None:
        index = self.index_of(key)
        return self.steps[index] if index is not None else None

    def position(self, key: int | None) -> int:
        """La place d'une étape, à partir de 1 (0 : absente)."""
        index = self.index_of(key)
        return index + 1 if index is not None else 0

    @property
    def current_step(self) -> Step | None:
        return self.get(self.current)

    @property
    def guiding(self) -> bool:
        return self.current is not None and self.current_step is not None

    @property
    def reached_count(self) -> int:
        return sum(1 for step in self.steps if step.reached)

    @property
    def unreached(self) -> list[Step]:
        return [step for step in self.steps if not step.reached]

    @property
    def finished(self) -> bool:
        return bool(self.steps) and all(step.reached for step in self.steps)

    def find(self, target: Step) -> Step | None:
        """L'étape qui est déjà ce but (le même emplacement, le même point), s'il y en a une."""
        return next((step for step in self.steps if step.same_place(target)), None)

    def as_json(self) -> str:
        return json.dumps(
            {
                "version": ROUTE_VERSION,
                "steps": [step.as_dict() for step in self.steps],
                "current": self.current,
                "paused": self.paused,
                "next_key": self.next_key,
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str | None) -> Route:
        """L'itinéraire mémorisé (méta `ground:route`) ; illisible ou absent : un itinéraire vide. Les étapes sans clé
        en reçoivent une, celles atteintes passent en tête."""
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        if not isinstance(data, Mapping):
            return cls()
        raw = data.get("steps")
        steps = [step for step in map(step_from_dict, raw if isinstance(raw, list) else []) if step is not None]
        fresh = max([_integer(data.get("next_key")) or 1, 1, *(step.key + 1 for step in steps)])
        seen: set[int] = set()
        keyed: list[Step] = []
        for step in steps:
            key = step.key
            if key <= 0 or key in seen:
                key, fresh = fresh, fresh + 1
            seen.add(key)
            keyed.append(replace(step, key=key))
        ordered = [step for step in keyed if step.reached] + [step for step in keyed if not step.reached]
        current, paused = _integer(data.get("current")), _integer(data.get("paused"))
        keys = {step.key for step in ordered}
        return cls(
            steps=tuple(ordered),
            current=current if current in keys else None,
            paused=paused if paused in keys else None,
            next_key=fresh,
        )


def _changed(route: Route, steps: Iterable[Step], **changes: Any) -> Route:
    """Un itinéraire changé : ses étapes, et ce qui change avec elles ; l'ordre d'avant l'optimisation s'oublie."""
    return replace(route, steps=tuple(steps), undo=None, gain=None, **changes)


def _first_unreached(steps: Sequence[Step]) -> int:
    """La place de la première étape non atteinte (la fin s'il n'y en a pas)."""
    return next((index for index, step in enumerate(steps) if not step.reached), len(steps))


def _next_unreached(steps: Sequence[Step], index: int, exclude: int | None = None) -> int | None:
    """La clé de la première étape non atteinte après la place `index` (en revenant au début), hormis `exclude`."""
    count = len(steps)
    for offset in range(1, count + 1):
        step = steps[(index + offset) % count]
        if not step.reached and step.key != exclude:
            return step.key
    return None


def go_to(route: Route, target: Step) -> tuple[Route, Step]:
    """« ➤ Y aller » : guider vers ce point maintenant. Sans itinéraire, il en devient la seule étape ; avec un
    itinéraire, il s'insère comme étape en cours (un détour) et l'itinéraire reprend après lui : rien n'est perdu. Déjà
    dans l'itinéraire, il en devient l'étape en cours sans être doublé (atteint, il redevient à atteindre)."""
    steps = list(route.steps)
    found = route.find(target)
    next_key = route.next_key
    if found is not None and not found.reached:
        return _changed(route, steps, current=found.key, paused=None), found
    if found is not None:
        steps.remove(found)
        step = replace(found, reached=False, arrived_m=None)
    else:
        step = replace(target, key=next_key, reached=False, arrived_m=None)
        next_key += 1
    here = route.current_step
    if here is not None and not here.reached and here.key in {s.key for s in steps}:
        position = next(index for index, s in enumerate(steps) if s.key == here.key)
    else:
        position = _first_unreached(steps)
    steps.insert(position, step)
    return _changed(route, steps, current=step.key, paused=None, next_key=next_key), step


def add(route: Route, target: Step) -> tuple[Route, Step, bool]:
    """« + Ajouter à l'itinéraire » : le point à la fin ; déjà présent, l'étape qui l'est, sans le doubler (vrai en
    troisième). Un itinéraire fini qu'affiche encore la barre reprend vers la nouvelle étape (l'enchaînement)."""
    found = route.find(target)
    if found is not None:
        return route, found, True
    step = replace(target, key=route.next_key, reached=False, arrived_m=None)
    current = route.current
    if route.guiding and route.finished:
        current = step.key
    return _changed(route, (*route.steps, step), current=current, next_key=route.next_key + 1), step, False


def add_many(route: Route, targets: Iterable[Step]) -> tuple[Route, list[Step]]:
    """Plusieurs points à la fin (« + Tous les emplacements à exploiter »), sans doublon ; les étapes ajoutées."""
    added: list[Step] = []
    for target in targets:
        route, step, already = add(route, target)
        if not already:
            added.append(step)
    return route, added


def move(route: Route, key: int, to_index: int) -> Route:
    """Une étape non atteinte à une autre place (glisser-déposer, ↑ ↓) ; les étapes atteintes restent en tête. L'étape
    en cours reste l'étape en cours, à sa nouvelle place."""
    index = route.index_of(key)
    if index is None or route.steps[index].reached:
        return route
    steps = list(route.steps)
    step = steps.pop(index)
    low = sum(1 for s in steps if s.reached)
    target = min(max(int(to_index), low), len(steps))
    if target == index:
        return route
    steps.insert(target, step)
    return _changed(route, steps)


def move_by(route: Route, key: int, delta: int) -> Route:
    """↑ (−1) ou ↓ (+1), Alt+↑ / Alt+↓ au clavier."""
    index = route.index_of(key)
    return route if index is None else move(route, key, index + delta)


def remove(route: Route, key: int) -> Route:
    """✕ : l'étape retirée ; l'étape en cours retirée, le guidage passe à la suivante non atteinte (aucune : il
    s'arrête)."""
    index = route.index_of(key)
    if index is None:
        return route
    current, paused = route.current, route.paused
    if key == current:
        current = _next_unreached(route.steps, index, exclude=key)
    if key == paused:
        paused = None
    steps = [step for step in route.steps if step.key != key]
    return _changed(route, steps, current=current, paused=paused)


def reverse(route: Route) -> Route:
    """« Inverser » : l'ordre des étapes non atteintes retourné ; l'étape en cours le reste."""
    head = [step for step in route.steps if step.reached]
    rest = [step for step in route.steps if not step.reached]
    if len(rest) < 2:
        return route
    return _changed(route, head + rest[::-1])


def clear(route: Route) -> Route:
    """« Vider » (confirmé par la fenêtre) : plus d'étape, plus de guidage."""
    return Route(next_key=route.next_key)


def restart(route: Route) -> Route:
    """« Recommencer » : toutes les étapes à atteindre de nouveau ; un guidage en cours repart de la première."""
    steps = [replace(step, reached=False, arrived_m=None) for step in route.steps]
    current = steps[0].key if steps and route.current is not None else None
    return _changed(route, steps, current=current, paused=None)


def skip(route: Route) -> Route:
    """« Suivant ▸ » : l'étape en cours sautée (elle reste, non atteinte), le guidage passe à la suivante non
    atteinte ; aucune autre : rien ne change."""
    index = route.index_of(route.current)
    if index is None:
        return route
    following = _next_unreached(route.steps, index, exclude=route.current)
    if following is None:
        return route
    return _changed(route, route.steps, current=following)


def set_current(route: Route, key: int) -> Route:
    """« Aller ici » (double-clic dans l'éditeur) : cette étape devient l'étape en cours ; atteinte, elle redevient à
    atteindre et passe derrière les étapes atteintes."""
    index = route.index_of(key)
    if index is None:
        return route
    steps = list(route.steps)
    step = steps[index]
    if step.reached:
        steps.pop(index)
        step = replace(step, reached=False, arrived_m=None)
        steps.insert(_first_unreached(steps), step)
    return _changed(route, steps, current=key, paused=None)


def start(route: Route) -> Route:
    """« Démarrer » ou « Reprendre » : le guidage reprend à l'étape où il s'était arrêté, sinon à la première non
    atteinte ; rien à atteindre : rien ne change."""
    if route.guiding:
        return route
    paused = route.get(route.paused)
    if paused is not None and not paused.reached:
        key: int | None = paused.key
    else:
        rest = route.unreached
        key = rest[0].key if rest else None
    if key is None:
        return route
    return _changed(route, route.steps, current=key, paused=None)


def stop(route: Route) -> Route:
    """✕ (ou Échap) : le guidage s'arrête, l'itinéraire reste ; « Reprendre » repartira de l'étape en cours."""
    if not route.guiding:
        return route
    step = route.current_step
    paused = step.key if step is not None and not step.reached else None
    return _changed(route, route.steps, current=None, paused=paused)


def arrive(route: Route, distance: float | None) -> tuple[Route, Step | None]:
    """L'arrivée sur l'étape en cours : elle est marquée atteinte (à `distance` mètres) et passe derrière les étapes
    déjà atteintes ; le guidage passe seul à la suivante non atteinte, après elle dans l'ordre (en revenant au début).
    Rend l'itinéraire et l'étape suivante ; None quand l'itinéraire est fini (l'étape atteinte reste l'étape en cours :
    la barre dit « itinéraire fini » jusqu'à ✕)."""
    index = route.index_of(route.current)
    if index is None or route.steps[index].reached:
        return route, None
    step = route.steps[index]
    following = _next_unreached(route.steps, index, exclude=step.key)
    steps = list(route.steps)
    steps.pop(index)
    reached = replace(step, reached=True, arrived_m=distance)
    steps.insert(sum(1 for s in steps if s.reached), reached)
    changed = _changed(route, steps, current=following if following is not None else reached.key, paused=None)
    return changed, changed.get(following)


# --- la direction ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Guidance:
    """Où est l'étape depuis ta position : sa distance (m), le cap à suivre, ton cap, le virage signé (négatif : à
    gauche ; None sans cap lu), la flèche relative, dans l'axe ou non, arrivé ou non, ta vitesse (m/s) et la durée (s)
    quand tu roules et que l'étape est encore loin."""

    distance: float
    bearing: float
    heading: float | None
    turn: float | None
    arrow: str
    aligned: bool
    arrived: bool
    speed: float | None = None
    eta: float | None = None


def turn_deg(bearing: float, heading: float) -> float:
    """L'écart signé de ton cap au cap à suivre, de −180 à 180 (négatif : tourner à gauche)."""
    return ((bearing - heading + 540.0) % 360.0) - 180.0


def arrow_for(turn: float | None) -> str:
    """La flèche du virage : ↑ droit devant, → à droite, ↓ derrière, ← à gauche, et les quatre diagonales ; « • »
    sans cap lu."""
    if turn is None:
        return NO_HEADING
    return ARROWS[int(((turn % 360.0) + 22.5) // 45.0) % 8]


def turn_kind(turn: float | None) -> str | None:
    """Ce que dit le virage : « ahead » dans l'axe (±5°), « around » au-delà de 150°, sinon « right » ou « left » ;
    None sans cap lu."""
    if turn is None:
        return None
    if abs(turn) <= ALIGNED_DEG:
        return "ahead"
    if abs(turn) > TURN_AROUND_DEG:
        return "around"
    return "right" if turn > 0 else "left"


def moment(stamp: str | None) -> datetime | None:
    """Return the observation timestamp, or None if unavailable."""
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def located(status: SurfaceStatus | None) -> bool:
    """Require a complete position and a finite positive radius before measuring distance."""
    return (
        status is not None
        and status.on_surface
        and valid_coordinates(status.latitude, status.longitude)
        and _positive_radius(status.radius) is not None
    )


def same_body(
    left: str | None, right: str | None, *, left_address: int | None = None, right_address: int | None = None
) -> bool:
    """Compare complete body names while rejecting contradictory known system addresses."""
    if left_address is not None and right_address is not None and left_address != right_address:
        return False
    return bool(left and right and left.strip().casefold() == right.strip().casefold())


def valid_coordinates(latitude: Any, longitude: Any) -> bool:
    """Accept finite coordinates in the same domain as stored route points."""
    lat, lon = _real(latitude), _real(longitude)
    return lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 360.0


@dataclass(frozen=True, slots=True)
class CoordinateBody:
    """A complete body name resolved within one frozen system context."""

    name: str
    known: bool = False
    problem: str | None = None


def coordinate_body(name: str, records: Sequence[Mapping[str, Any]], selected: str | None = None) -> CoordinateBody:
    """Resolve case-insensitively without guessing a suffix, another system or a landable body."""
    name = name.strip()
    if not name:
        return CoordinateBody(name, problem="empty")
    matches = [row for row in records if same_body(name, row.get("body_name"))]
    if len(matches) > 1 and selected is not None:
        matches = [row for row in matches if row.get("body_name") == selected]
    if len(matches) > 1:
        return CoordinateBody(name, problem="ambiguous")
    if not matches:
        return CoordinateBody(name)
    row = matches[0]
    canonical = str(row["body_name"])
    eligible = row.get("landable") == 1 or (row.get("mining_locations") or 0) > 0
    if not eligible and row.get("landable") == 0:
        return CoordinateBody(canonical, problem="non_landable")
    return CoordinateBody(canonical, known=eligible)


def _positive_radius(value: Any) -> float | None:
    radius = _real(value)
    return radius if radius is not None and radius > 0.0 else None


def position_system_address(status: SurfaceStatus | None, live: Mapping[str, Any]) -> int | None:
    """Associate a position with the live visit only when it was read after that visit began."""
    address = _integer(live.get("system_address"))
    arrived = moment(live.get("arrived_at") or (live.get("visit") or {}).get("arrived_at"))
    read = moment(status.at) if status is not None else None
    if (
        address is None
        or not located(status)
        or arrived is None
        or read is None
        or arrived.tzinfo is None
        or read.tzinfo is None
        or read < arrived
    ):
        return None
    return address


def position_age(status: SurfaceStatus | None, now: datetime | None) -> float | None:
    """Age of the game's position reading, independent of the target or window."""
    stamp = moment(status.at) if status is not None else None
    if stamp is None or stamp.tzinfo is None or now is None:
        return None
    return max((now - stamp).total_seconds(), 0.0)


def position_stale(age: float | None) -> bool:
    """Use the same freshness boundary for every surface showing the position."""
    return age is not None and age > STALE_SECONDS


def trail_with(trail: Sequence[SurfaceStatus], status: SurfaceStatus | None) -> tuple[SurfaceStatus, ...]:
    """Les dernières lectures distinctes (la plus ancienne d'abord), pour ta vitesse : une nouvelle lecture s'ajoute,
    celle de la même seconde la remplace, celles de plus de `TRAIL_SECONDS` avant elle s'oublient."""
    if status is None or not located(status):
        return tuple(trail)
    kept = list(trail)
    if kept and kept[-1] == status:
        return tuple(kept)
    if kept and kept[-1].at == status.at:
        kept[-1] = status
    else:
        kept.append(status)
    newest = moment(status.at)
    if newest is None:
        return (status,)
    return tuple(
        item
        for item in kept
        if (when := moment(item.at)) is not None and 0.0 <= (newest - when).total_seconds() <= TRAIL_SECONDS
    )


def speed_of(trail: Sequence[SurfaceStatus], now: datetime | None = None) -> float | None:
    """Ta vitesse (m/s) sur tes deux dernières lectures distinctes du même corps, au plus `MAX_GAP` secondes l'une de
    l'autre ; None arrêté (sous `MIN_SPEED`), sans deux lectures, ou quand la dernière a plus de `MAX_GAP` secondes
    (`Status.json` ne s'écrit plus : tu ne bouges plus, ou le jeu est fermé)."""
    if len(trail) < 2:
        return None
    last = trail[-1]
    newest = moment(last.at)
    if newest is None or not located(last):
        return None
    if now is not None and (now - newest).total_seconds() > MAX_GAP:
        return None
    for previous in reversed(trail[:-1]):
        before = moment(previous.at)
        if before is None or not same_body(previous.body, last.body) or not located(previous):
            return None
        gap = (newest - before).total_seconds()
        if gap <= 0.0:
            continue  # la même seconde : la lecture d'avant
        if gap > MAX_GAP:
            return None
        moved = ground.distance_m(
            float(previous.latitude),  # type: ignore[arg-type]
            float(previous.longitude),  # type: ignore[arg-type]
            float(last.latitude),  # type: ignore[arg-type]
            float(last.longitude),  # type: ignore[arg-type]
            float(last.radius),  # type: ignore[arg-type]
        )
        rate = moved / gap
        return rate if rate >= MIN_SPEED else None
    return None


def bearing_to(status: SurfaceStatus | None, latitude: float, longitude: float) -> float | None:
    """Le cap à suivre de ta position vers un point (sans rayon : seule la direction compte)."""
    if (
        status is None
        or not status.on_surface
        or not valid_coordinates(status.latitude, status.longitude)
        or not valid_coordinates(latitude, longitude)
    ):
        return None
    return ground.bearing_deg(float(status.latitude), float(status.longitude), latitude, longitude)  # type: ignore[arg-type]


def guidance(
    status: SurfaceStatus | None,
    step: Step,
    speed: float | None = None,
    *,
    system_address: int | None = None,
    position_compatible: bool = True,
) -> Guidance | None:
    """La direction de l'étape depuis ta position ; None quand tu n'es pas sur son corps (ou sans position lue). En
    vol, le même calcul : l'altitude n'entre pas."""
    if (
        status is None
        or not position_compatible
        or not located(status)
        or not valid_coordinates(step.latitude, step.longitude)
        or not same_body(status.body, step.body, left_address=system_address, right_address=step.system_address)
    ):
        return None
    latitude, longitude = float(status.latitude), float(status.longitude)  # type: ignore[arg-type]
    distance = ground.distance_m(latitude, longitude, step.latitude, step.longitude, float(status.radius))  # type: ignore[arg-type]
    bearing = ground.bearing_deg(latitude, longitude, step.latitude, step.longitude)
    raw_heading = _real(status.heading)
    heading = raw_heading % 360.0 if raw_heading is not None else None
    turn = turn_deg(bearing, heading) if heading is not None else None
    arrived = distance <= step.arrival_m
    eta = distance / speed if speed and distance > ETA_FROM_M and not arrived else None
    return Guidance(
        distance=distance,
        bearing=bearing,
        heading=heading,
        turn=turn,
        arrow=arrow_for(turn),
        aligned=turn is not None and abs(turn) <= ALIGNED_DEG,
        arrived=arrived,
        speed=speed,
        eta=eta,
    )


@dataclass(frozen=True, slots=True)
class Arrival:
    """La dernière arrivée : l'étape atteinte, l'instant, l'étape vers laquelle le guidage est passé."""

    step: Step
    at: datetime
    following: int | None


@dataclass(frozen=True, slots=True)
class GuideView:
    """Ce que montrent la barre, la mini-boussole et l'éditeur : l'itinéraire, l'état (`OFF`, `ON_WAY`, `ARRIVED`,
    `FINISHED`, `ELSEWHERE`, `UNKNOWN`), l'étape en cours et sa place, la direction, la lecture de `Status.json`, son
    âge (s) et si elle est ancienne, l'étape tout juste atteinte, ta vitesse ; `rigs`, la portée de tes foreuses dans
    le Rhino (`ground.RigRange`, D229 ; None hors sortie, posée par le moteur)."""

    route: Route
    state: str
    step: Step | None = None
    position: int = 0
    total: int = 0
    guidance: Guidance | None = None
    status: SurfaceStatus | None = None
    age: float | None = None
    stale: bool = False
    arrived: Step | None = None
    speed: float | None = None
    rigs: ground.RigRange | None = None
    system_address: int | None = None
    position_compatible: bool = True

    @property
    def arrival_due(self) -> bool:
        """L'étape en cours est atteinte sur une lecture fraîche : à marquer, et passer à la suivante."""
        return (
            self.state in (ON_WAY, ARRIVED)
            and self.guidance is not None
            and self.guidance.arrived
            and not self.stale
            and self.step is not None
            and not self.step.reached
        )


def view(
    route: Route,
    status: SurfaceStatus | None,
    trail: Sequence[SurfaceStatus] = (),
    now: datetime | None = None,
    arrival: Arrival | None = None,
    *,
    system_address: int | None = None,
    position_compatible: bool = True,
) -> GuideView:
    """L'état du guidage à cet instant (section 3 de la spécification)."""
    step = route.current_step
    if step is None:
        return GuideView(route, OFF, system_address=system_address, position_compatible=position_compatible)
    position, total = route.position(step.key), len(route.steps)
    age = position_age(status, now)
    stale = position_stale(age)
    speed = speed_of(trail, now)
    common: dict[str, Any] = {
        "step": step,
        "position": position,
        "total": total,
        "status": status,
        "age": age,
        "stale": stale,
        "speed": speed,
        "system_address": system_address,
        "position_compatible": position_compatible,
    }
    if step.reached:
        return GuideView(route, FINISHED, arrived=step, **common)
    found = guidance(status, step, speed, system_address=system_address, position_compatible=position_compatible)
    if (
        arrival is not None
        and arrival.following == step.key
        and now is not None
        and 0.0 <= (now - arrival.at).total_seconds() < ARRIVAL_SHOW_SECONDS
    ):
        # l'étape suivante peut être sur un autre corps : l'arrivée se dit quand même, sans sa direction
        return GuideView(route, ARRIVED, guidance=found, arrived=arrival.step, **common)
    if status is None:
        return GuideView(route, UNKNOWN, **common)
    if found is None:
        return GuideView(route, ELSEWHERE, **common)
    return GuideView(route, ON_WAY, guidance=found, **common)


# --- l'ordre de passage, les distances, l'ordre optimisé ----------------------------------------------------------


def travel_order(route: Route) -> list[Step]:
    """Les étapes non atteintes dans l'ordre où le guidage les prendra : l'étape en cours, celles qui la suivent, puis
    celles d'avant elle (l'enchaînement revient au début) ; sans guidage, dans l'ordre de l'itinéraire."""
    rest = route.unreached
    step = route.current_step
    if step is None or step.reached:
        return rest
    index = next(i for i, s in enumerate(rest) if s.key == step.key)
    return rest[index:] + rest[:index]


@dataclass(frozen=True, slots=True)
class Leg:
    """Le tronçon qui mène à une étape : depuis toi (`from_you`) ou depuis l'étape d'avant ; sa longueur (m), None
    quand elle ne se mesure pas (un autre corps : `other_body`, ou sans rayon connu)."""

    distance: float | None
    from_you: bool = False
    other_body: bool = False


def _radius(
    step: Step, other: Step | None, here: SurfaceStatus | None, system_address: int | None = None
) -> float | None:
    if (
        located(here)
        and here is not None
        and same_body(here.body, step.body, left_address=system_address, right_address=step.system_address)
    ):
        return float(here.radius)  # type: ignore[arg-type]
    return _positive_radius(step.radius) or (
        _positive_radius(other.radius)
        if other is not None
        and same_body(step.body, other.body, left_address=step.system_address, right_address=other.system_address)
        else None
    )


def legs(route: Route, here: SurfaceStatus | None, *, system_address: int | None = None) -> dict[int, Leg]:
    """Les tronçons de l'itinéraire, par clé d'étape non atteinte : de toi à la première (sur son corps), puis d'une
    étape à la suivante (sur le même corps ; « autre corps » sinon)."""
    out: dict[int, Leg] = {}
    previous: Step | None = None
    for step in travel_order(route):
        if previous is None:
            if (
                located(here)
                and here is not None
                and same_body(here.body, step.body, left_address=system_address, right_address=step.system_address)
            ):
                distance = ground.distance_m(
                    float(here.latitude),  # type: ignore[arg-type]
                    float(here.longitude),  # type: ignore[arg-type]
                    step.latitude,
                    step.longitude,
                    float(here.radius),  # type: ignore[arg-type]
                )
                out[step.key] = Leg(distance, from_you=True)
            else:
                out[step.key] = Leg(None, from_you=True, other_body=located(here))
        elif not same_body(
            previous.body, step.body, left_address=previous.system_address, right_address=step.system_address
        ):
            out[step.key] = Leg(None, other_body=True)
        else:
            radius = _radius(step, previous, here, system_address)
            distance = (
                ground.distance_m(previous.latitude, previous.longitude, step.latitude, step.longitude, radius)
                if radius
                else None
            )
            out[step.key] = Leg(distance)
        previous = step
    return out


def total_length(route: Route, here: SurfaceStatus | None, *, system_address: int | None = None) -> float | None:
    """La longueur de ce qui reste (les tronçons mesurables) ; None quand aucun ne l'est."""
    known = [
        leg.distance for leg in legs(route, here, system_address=system_address).values() if leg.distance is not None
    ]
    return sum(known) if known else None


def _angle(a: tuple[float, float], b: tuple[float, float]) -> float:
    """La distance sur la sphère unité : l'ordre des étapes d'un même corps ne dépend pas de son rayon."""
    return ground.distance_m(a[0], a[1], b[0], b[1], 1.0)


def _path(start: tuple[float, float] | None, points: Sequence[tuple[float, float]], order: Sequence[int]) -> float:
    total = 0.0
    previous = start
    for index in order:
        if previous is not None:
            total += _angle(previous, points[index])
        previous = points[index]
    return total


def _nearest_first(start: tuple[float, float] | None, points: Sequence[tuple[float, float]]) -> list[int]:
    """Le plus proche d'abord, depuis `start` (sans lui, depuis le premier point, qui reste premier)."""
    remaining = list(range(len(points)))
    order: list[int] = []
    previous = start
    if previous is None and remaining:
        order.append(remaining.pop(0))
        previous = points[order[0]]
    while remaining:
        here = previous
        best = min(remaining, key=lambda i: _angle(here, points[i]))  # type: ignore[arg-type]
        remaining.remove(best)
        order.append(best)
        previous = points[best]
    return order


def _two_opt(start: tuple[float, float] | None, points: Sequence[tuple[float, float]], order: list[int]) -> list[int]:
    """Des échanges de deux tronçons (un tronçon retourné) tant qu'ils raccourcissent le chemin ouvert ; le départ (toi,
    ou le premier point sans toi) ne bouge pas."""
    path = [start, *(points[i] for i in order)] if start is not None else [points[i] for i in order]
    ids: list[int | None] = [None, *order] if start is not None else list(order)
    count = len(path)
    if count < 4:
        return [i for i in ids if i is not None]
    improved = True
    passes = 0
    while improved and passes < 50:
        improved = False
        passes += 1
        for i in range(1, count - 1):
            for j in range(i + 1, count):
                a, b = path[i - 1], path[i]
                c = path[j]
                d = path[j + 1] if j + 1 < count else None
                before = _angle(a, b) + (_angle(c, d) if d is not None else 0.0)  # type: ignore[arg-type]
                after = _angle(a, c) + (_angle(b, d) if d is not None else 0.0)  # type: ignore[arg-type]
                if after < before - 1e-12:
                    path[i : j + 1] = path[i : j + 1][::-1]
                    ids[i : j + 1] = ids[i : j + 1][::-1]
                    improved = True
    return [i for i in ids if i is not None]


def best_order(start: tuple[float, float] | None, points: Sequence[tuple[float, float]]) -> list[int]:
    """L'ordre le plus court des points d'un corps, depuis `start` (ta position) : le plus proche d'abord, puis amélioré
    par échanges (2-opt) jusqu'à `TWO_OPT_LIMIT` points ; sans `start`, le premier point reste le départ."""
    order = _nearest_first(start, points)
    if len(points) <= TWO_OPT_LIMIT:
        order = _two_opt(start, points, order)
    return order


def optimise(
    route: Route,
    here: SurfaceStatus | None,
    radius: Callable[[str], float | None] | None = None,
    *,
    system_address: int | None = None,
) -> Route:
    """« Optimiser l'ordre » : l'ordre le plus court des étapes non atteintes depuis ta position (sur le même corps ;
    ailleurs, depuis la première étape du corps), corps par corps (le tien d'abord, puis les autres dans l'ordre de
    l'itinéraire). Garde l'ordre d'avant (`undo`) et les deux longueurs (`gain`, en mètres, quand le rayon du corps est
    connu : ta lecture, une étape, ou `radius`). Pendant un guidage, l'étape en cours devient la première du nouvel
    ordre."""
    rest = travel_order(route)
    if len(rest) < 2:
        return route
    bodies: list[tuple[str, int | None]] = []
    for step in rest:
        identity = (step.body.strip().casefold(), step.system_address)
        if identity not in bodies:
            bodies.append(identity)
    if located(here) and here is not None:
        mine = next((key for key in bodies if key == (str(here.body).strip().casefold(), system_address)), None)
        if mine is not None:
            bodies.remove(mine)
            bodies.insert(0, mine)
    ordered: list[Step] = []
    before_m = after_m = 0.0
    measured = False
    for identity in bodies:
        group = [step for step in rest if (step.body.strip().casefold(), step.system_address) == identity]
        body = group[0].body
        points = [(step.latitude, step.longitude) for step in group]
        mine = (
            located(here)
            and here is not None
            and same_body(here.body, body, left_address=system_address, right_address=identity[1])
        )
        origin = (float(here.latitude), float(here.longitude)) if mine and here is not None else None  # type: ignore[arg-type]
        order = best_order(origin, points)
        size = (
            float(here.radius)  # type: ignore[arg-type]
            if mine and here is not None
            else next((_positive_radius(step.radius) for step in group if _positive_radius(step.radius)), None)
            or (_positive_radius(radius(body)) if radius else None)
        )
        if size:
            before_m += _path(origin, points, range(len(points))) * size
            after_m += _path(origin, points, order) * size
            measured = True
        ordered.extend(group[i] for i in order)
    head = [step for step in route.steps if step.reached]
    undo = (tuple(step.key for step in route.steps), route.current)
    current = route.current
    if route.guiding and route.current_step is not None and not route.current_step.reached:
        current = ordered[0].key
    changed = _changed(route, head + ordered, current=current)
    return replace(changed, undo=undo, gain=(after_m, before_m) if measured else None)


def undo_optimise(route: Route) -> Route:
    """« Annuler » : l'ordre d'avant le dernier « Optimiser l'ordre », s'il n'a pas changé depuis."""
    if route.undo is None:
        return route
    keys, current = route.undo
    by_key = {step.key: step for step in route.steps}
    if set(keys) != set(by_key):
        return replace(route, undo=None, gain=None)
    steps = [by_key[key] for key in keys]
    return _changed(route, steps, current=current if current in by_key or current is None else route.current)


# --- l'emplacement le plus proche à exploiter (la ligne « Session de minage » de l'écran Ici) ----------------------


def nearest_workable(spots: Sequence[ground.Spot], status: SurfaceStatus | None) -> tuple[ground.Spot, float] | None:
    """L'emplacement noté le plus proche de ta position sur ton corps, situé, ni épuisé ni sans intérêt, et sa
    distance ; None sans position sur un corps ou sans emplacement à exploiter."""
    if status is None or not located(status):
        return None
    best: tuple[ground.Spot, float] | None = None
    for spot in spots:
        if spot.body != status.body or spot.state or not spot.located:
            continue
        gap = ground.distance_m(
            float(status.latitude),  # type: ignore[arg-type]
            float(status.longitude),  # type: ignore[arg-type]
            float(spot.latitude),  # type: ignore[arg-type]
            float(spot.longitude),  # type: ignore[arg-type]
            float(status.radius),  # type: ignore[arg-type]
        )
        if best is None or gap < best[1]:
            best = (spot, gap)
    return best
