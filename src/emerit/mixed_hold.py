# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Soute mêlée conseillée (5 octobre 2026) : sur un anneau où tu as prospecté, quels cailloux garder pour que la boucle
rapporte le plus de mérites à l'heure.

Ce que le conseil croise :

- la distribution des teneurs de tes prospections sur l'anneau (`ProspectedAsteroid` de tes sessions là-bas, les
  cailloux intacts seulement) : chaque prospection tire un caillou de cette distribution ;
- la valeur d'une tonne de chaque marchandise à son meilleur acheteur (les mérites par tonne de l'évaluation) ;
- la loi du temps de minage et le rendement d'un caillou gardé de la classe de l'anneau (`[mining.mixed_hold]`, loi
  M3 recalée sur tes sessions) ;
- la soute à remplir et le trajet de la boucle.

Un caillou se garde quand ce qu'il rapporte dépasse ce que son temps rapporterait au rythme `R` (mérites par seconde) ;
`R` est celui qui donne à la boucle (soute pleine, puis trajet) le plus de mérites à l'heure. D'où un seuil de teneur
par marchandise, pour un caillou qui ne porte qu'elle : teneur ≥ R × temps d'un caillou gardé ÷ (tonnes par point ×
(mérites par tonne − R × temps d'une tonne)) ; un caillou qui en porte plusieurs se juge sur leur somme. Le mélange
part de la meilleure marchandise seule et prend les autres, des mieux payées aux moins bien, tant que la boucle y
gagne. C'est une estimation : le journal ne dit ni quel caillou tu as gardé, ni s'il était dans un hotspot."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from emerit.rules import GameRules, MixedHoldClass, MixedHoldRules

ASTEROID_METHODS = frozenset({"laser", "abrasion", "subsurface"})  # ce que la teneur prospectée décrit
STEPS = 400  # finesse de la recherche du rythme `R`


@dataclass(frozen=True, slots=True)
class Policy:
    """Une règle de tri et ce qu'elle donne : les marchandises raffinées, le rythme `rate` (mérites par seconde) qu'un
    caillou doit valoir, la part des cailloux gardés, les tonnes par prospection, le temps de minage d'une soute, la
    boucle, ses mérites à l'heure et par tonne, et le seuil de teneur de chaque marchandise (en %)."""

    commodities: tuple[str, ...]
    rate: float
    kept_share: float
    tons_per_prospect: float
    mining_seconds: float
    loop_seconds: float
    merits_per_hour: float
    merits_per_ton: float
    thresholds: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Advice:
    """Le conseil d'un anneau : la meilleure règle (`best`), la meilleure marchandise seule (`single`), ce que le
    mélange y gagne, sur combien de prospections, et le trajet compté (None : minage seul)."""

    ring: str
    ring_class: str
    asteroids: int
    best: Policy
    single: Policy
    gain: float
    trip_seconds: float | None

    @property
    def mixed(self) -> bool:
        return len(self.best.commodities) > 1


def ring_asteroids(conn: sqlite3.Connection, address: int, ring: str) -> list[dict[str, float]] | None:
    """Return unknown until source events can be attributed to sessions reliably.

    Timestamp intervals alone cannot establish event ownership, coverage or the
    denominator. A later source must provide event-level attribution from the
    same derivation snapshot before this recommendation can be reconstructed.
    """
    return None


def _evaluate(
    asteroids: Sequence[Mapping[str, float]],
    values: Mapping[str, float],
    wanted: frozenset[str],
    rate: float,
    law: MixedHoldClass,
    rules: MixedHoldRules,
    hold: float,
    trip: float | None,
) -> Policy | None:
    """Ce que donne la règle « garder un caillou qui vaut au moins `rate` mérites par seconde de son temps »."""
    k, scale = law.tons_per_point, law.time_scale
    prospect, kept_cost, per_ton = rules.prospect_seconds * scale, rules.kept_seconds * scale, rules.ton_seconds * scale
    tons = value = seconds = 0.0
    kept = 0
    for asteroid in asteroids:
        seconds += prospect
        got = sum(k * asteroid[c] for c in wanted if c in asteroid)
        if got <= 0:
            continue
        worth = sum(k * asteroid[c] * values[c] for c in wanted if c in asteroid)
        cost = kept_cost + per_ton * got
        if worth >= rate * cost:
            kept += 1
            tons += got
            value += worth
            seconds += cost
    count = len(asteroids)
    if tons <= 0 or count == 0:
        return None
    per_prospect = tons / count
    prospects = hold / per_prospect  # prospections pour remplir la soute
    mining = prospects * seconds / count
    loop = mining + (trip or 0.0)
    thresholds = {
        c: round(rate * kept_cost / (k * (values[c] - per_ton * rate)), 1)
        for c in sorted(wanted)
        if values[c] - per_ton * rate > 0
    }
    return Policy(
        commodities=tuple(sorted(wanted, key=lambda c: -values[c])),
        rate=rate,
        kept_share=kept / count,
        tons_per_prospect=per_prospect,
        mining_seconds=mining,
        loop_seconds=loop,
        merits_per_hour=prospects * value / count / loop * 3600.0,
        merits_per_ton=value / tons,
        thresholds=thresholds,
    )


def _best(
    asteroids: Sequence[Mapping[str, float]],
    values: Mapping[str, float],
    wanted: frozenset[str],
    law: MixedHoldClass,
    rules: MixedHoldRules,
    hold: float,
    trip: float | None,
) -> Policy | None:
    """La règle de tri qui donne à la boucle le plus de mérites à l'heure, pour ces marchandises."""
    ceiling = max(values[c] for c in wanted) / (rules.ton_seconds * law.time_scale)  # aucune tonne ne vaut plus
    best: Policy | None = None
    for step in range(STEPS + 1):
        found = _evaluate(asteroids, values, wanted, ceiling * step / STEPS, law, rules, hold, trip)
        if found is not None and (best is None or found.merits_per_hour > best.merits_per_hour):
            best = found
    return best


def advise(
    asteroids: Sequence[Mapping[str, float]],
    values: Mapping[str, float],
    ring: str,
    ring_class: str | None,
    rules: GameRules,
    hold: float | None,
    trip_seconds: float | None = None,
) -> Advice | None:
    """La soute conseillée sur cet anneau ; None sans mesure de sa classe, sous `min_asteroids` prospections, sans soute
    ou sans marchandise vendable. `values` : mérites par tonne de chaque marchandise à son meilleur acheteur."""
    mixed = rules.mixed_hold
    law = mixed.for_class(ring_class)
    if law is None or not hold or len(asteroids) < mixed.min_asteroids:
        return None
    present = {c for asteroid in asteroids for c in asteroid}
    sellable = sorted((c for c in present if float(values.get(c) or 0) > 0), key=lambda c: -float(values[c]))
    if not sellable:
        return None
    worth = {c: float(values[c]) for c in sellable}
    singles = [p for c in sellable if (p := _best(asteroids, worth, frozenset({c}), law, mixed, hold, trip_seconds))]
    if not singles:
        return None
    single = max(singles, key=lambda p: p.merits_per_hour)
    best, chosen = single, set(single.commodities)
    for commodity in sellable:
        if commodity in chosen:
            continue
        trial = _best(asteroids, worth, frozenset(chosen | {commodity}), law, mixed, hold, trip_seconds)
        if trial is not None and trial.merits_per_hour > best.merits_per_hour * (1.0 + 1e-6):
            best, chosen = trial, chosen | {commodity}
    gain = best.merits_per_hour / single.merits_per_hour - 1.0 if single.merits_per_hour > 0 else 0.0
    return Advice(ring, str(ring_class), len(asteroids), best, single, round(gain, 4), trip_seconds)


def for_candidate(conn: sqlite3.Connection, c: Mapping[str, Any], rules: GameRules) -> Advice | None:
    """Le conseil de l'anneau où l'évaluation fait miner : celui de la vente retenue (l'anneau de l'appui en
    acquisition), aux mérites par tonne de ses options, pénalités du système comprises comme dans la fiche, pour la
    soute de l'évaluation et le trajet de sa boucle quand elle le chiffre ; None hors minage d'anneau mesurable."""
    if c.get("best_method") not in ASTEROID_METHODS:
        return None
    evidence = c.get("evidence") or {}
    options = [o for o in evidence.get("alternatives") or [] if o.get("usable")]
    retained = next(
        (
            o
            for o in options
            if (o.get("commodity"), o.get("station")) == (c.get("best_commodity"), c.get("best_station"))
        ),
        None,
    )
    if retained is None or not retained.get("site"):
        return None
    ring, ring_class = str(retained["site"]), retained.get("site_class")
    source = evidence.get("acquisition_source") or {}
    address = source.get("address") if source else c.get("system_address")
    if address is None:
        return None
    merit = c.get("merit_score") or {}
    scale = float((merit.get("penalty") or {}).get("value") or 1.0)
    values: dict[str, float] = {}
    for option in options:
        if option.get("method") not in ASTEROID_METHODS or option.get("merits_per_ton") is None:
            continue
        name = str(option["commodity"])
        values[name] = max(values.get(name, 0.0), float(option["merits_per_ton"]) * scale)
    hold = next((evidence[k] for k in ("mining_capacity", "cargo_capacity") if isinstance(evidence.get(k), int)), None)
    trip = None
    share = merit.get("loop_share")
    rate = (merit.get("tons_per_hour") or {}).get("value")
    if hold and share and rate and 0 < float(share) < 1:
        fill = float(hold) / float(rate) * 3600.0
        trip = fill * (1.0 / float(share) - 1.0)
    asteroids = ring_asteroids(conn, int(address), ring)
    if asteroids is None:
        return None
    return advise(asteroids, values, ring, ring_class, rules, hold, trip)
