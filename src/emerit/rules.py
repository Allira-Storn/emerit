# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Règles de jeu versionnées, lues depuis des fichiers TOML (embarqués ou fournis par EMERIT_RULES_FILE).

Aucune règle n'est codée en dur dans le moteur. Trois fichiers :

- `data/asteroid_mining.toml`, adapted from the Elite Dangerous Wiki: hotspot, core and grouped surface or
  subsurface availability by ring class. Separate observations in the rules identify individual tools.
- `data/game_rules.toml` : capitales, états hostiles, politique des carriers, seuils de vérification, table du
  minage planétaire (Rhino) par type de corps, et surcharges éventuelles de la table des astéroïdes ;
- `data/state_prices.toml`, généré par `tools/measure_state_prices.py` depuis les relevés de marché : prix des
  minerais selon l'état BGS de la faction qui contrôle la station (Boom, Infrastructure Failure…).
"""

from __future__ import annotations

import hashlib
import json
import math
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from emerit import i18n, terms
from emerit import rank_prose as prose
from emerit.bgs import bgs_states, same_faction
from emerit.i18n import N_
from emerit.powerplay import canonical_power, iso_utc, parse_timestamp

RING_CLASS_ALIASES: dict[str, str] = {
    "eringclass_metalic": "metallic",
    "eringclass_metallic": "metallic",
    "metallic": "metallic",
    "metalic": "metallic",
    "eringclass_metalrich": "metal_rich",
    "metal rich": "metal_rich",
    "metalrich": "metal_rich",
    "metal_rich": "metal_rich",
    "metal-rich": "metal_rich",
    "eringclass_rocky": "rocky",
    "rocky": "rocky",
    "eringclass_icy": "icy",
    "icy": "icy",
}

RESERVE_ALIASES: dict[str, str] = {
    "pristineresources": "pristine",
    "pristine": "pristine",
    "majorresources": "major",
    "major": "major",
    "commonresources": "common",
    "common": "common",
    "lowresources": "low",
    "low": "low",
    "depletedresources": "depleted",
    "depleted": "depleted",
}

RES_RANK: dict[str, int] = {"res_hazardous": 3, "res_high": 2, "res": 1, "res_low": 0}

# Cinq méthodes : quatre sur astéroïdes (par type d'anneau) et le minage planétaire au Rhino (par type de corps).
METHODS: tuple[str, ...] = ("laser", "abrasion", "subsurface", "core", "planetary")
ASTEROID_METHODS: tuple[str, ...] = ("laser", "abrasion", "subsurface", "core")
METHOD_LABELS: dict[str, str] = {
    "laser": N_("laser"),
    "abrasion": N_("abrasion"),
    "subsurface": N_("sous-surface"),
    "core": N_("cœur"),
    "planetary": N_("planétaire (Rhino)"),
}
METHOD_ALIASES: dict[str, str] = {
    "laser": "laser",
    "abrasion": "abrasion",
    "abrasive": "abrasion",
    "sd": "abrasion",
    "subsurface": "subsurface",
    "sub-surface": "subsurface",
    "sous-surface": "subsurface",
    "soussurface": "subsurface",
    "ssd": "subsurface",
    "core": "core",
    "coeur": "core",
    "cœur": "core",
    "deep": "core",
    "planetary": "planetary",
    "planetaire": "planetary",
    "planétaire": "planetary",
    "planete": "planetary",
    "rhino": "planetary",
    "surface": "planetary",
    "sol": "planetary",
}
RING_CLASSES: tuple[str, ...] = ("rocky", "metal_rich", "metallic", "icy")

# Types de corps posables du minage planétaire, tels que le jeu les écrit dans `Scan.PlanetClass`.
BODY_CLASS_ALIASES: dict[str, str] = {
    "high metal content body": "hmc",
    "high metal content world": "hmc",
    "hmc": "hmc",
    "metal rich body": "metal_rich",
    "metal-rich body": "metal_rich",
    "metal_rich": "metal_rich",
    "rocky body": "rocky",
    "rocky": "rocky",
    "rocky ice body": "rocky_ice",
    "rocky ice world": "rocky_ice",
    "rocky_ice": "rocky_ice",
    "icy body": "icy",
    "icy": "icy",
}
# Les noms des classes de corps, d'anneau, des réserves, des outils, des activités et des avantages d'escadron sont des
# termes du jeu (`emerit.terms`, data/game_terms.toml) ; ce module ne garde que les clés et les règles.

# tailles d'un module de minage, dans la langue de l'interface (vocabulaire d'Emerit, hors termes du jeu)
TOOL_SIZE_LABELS = {"small": N_("petit"), "medium": N_("moyen"), "large": N_("grand"), "huge": N_("très grand")}


def parse_tool_signature(signature: str) -> list[tuple[str, str]]:
    """Signature d'outillage -> [(famille, taille)] ; « miningtoolv2_large+laser_medium » en deux paires."""
    out: list[tuple[str, str]] = []
    for part in (signature or "").split("+"):
        part = part.strip()
        if not part:
            continue
        family, _sep, size = part.rpartition("_")
        if not family:
            family, size = part, ""
        out.append((family, size))
    return out


def normalize_ring_class(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return RING_CLASS_ALIASES.get(value.strip().lower())


def normalize_reserve(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return RESERVE_ALIASES.get(value.strip().lower())


# Niveaux de pénalité affichés par le panneau Powerplay du jeu (SSP, BFP), du plus doux au plus sévère ; leurs noms
# sont des termes du jeu (`emerit.terms`, famille `penalty_level`), les codes des colonnes étroites ceux d'Emerit.
PENALTY_LEVELS: tuple[str, ...] = ("standard", "moderate", "high", "very_high")
PENALTY_SHORT: dict[str, str] = {"standard": "S", "moderate": "M", "high": "H", "very_high": "VH"}
# Les définitions de la SSP et de la BFP citent leurs multiplicateurs : elles sont produites depuis le fichier de
# règles, dans l'interface (`present.ssp_definition`, `present.bfp_definition`), jamais écrites ici. La note nomme les
# niveaux dans les termes affichés et dit lesquels sont relevés sur le panneau, lesquels sont des mots d'Emerit
# (`present.penalty_note`, d'après le statut de chaque terme) : jamais « affichés par le panneau » pour un mot à
# confirmer.
PENALTY_NOTE = {
    "panel": N_("Niveaux affichés par le panneau Powerplay du jeu : {0}."),
    "emerit": N_("Niveaux de pénalité, du plus doux au plus sévère : {0} (libellés d'Emerit, à confirmer en jeu)."),
    "mixed": N_(
        "Niveaux de pénalité, du plus doux au plus sévère : {0} ; lus sur le panneau Powerplay du jeu : {1} ;"
        " libellés d'Emerit, à confirmer en jeu : {2}."
    ),
}
PENALTY_LEARNING = N_(
    "Frontier ne publie ni seuils ni coefficients : Emerit apprend les multiplicateurs sur tes ventes appariées et sur"
    " tes dons."
)
# Activité de sape « vente de minerai » dans la liste des vulnérabilités ([powerplay.vulnerabilities]).
MINING_ACTIVITY = "sell_mined_resources"


def normalize_penalty(value: Any) -> str | None:
    """Niveau de pénalité normalisé (« Very High », « very-high », « VH » -> very_high) ; None si inconnu."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace("-", " ").replace("_", " ")
    aliases = {
        "standard": "standard",
        "s": "standard",
        "std": "standard",
        "moderate": "moderate",
        "m": "moderate",
        "mod": "moderate",
        "high": "high",
        "h": "high",
        "very high": "very_high",
        "vh": "very_high",
        "veryhigh": "very_high",
    }
    # les termes des deux clients aussi : « très élevée », « standard » (famille `penalty_level`)
    return aliases.get(text) or terms.canonical("penalty_level", value)


def normalize_body_class(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return BODY_CLASS_ALIASES.get(value.strip().lower())


def parse_methods(value: str | None, default: frozenset[str] = frozenset({"laser"})) -> frozenset[str]:
    """Ensemble de méthodes à partir d'une liste séparée par des virgules ; ValueError si une est inconnue."""
    if value is None or not value.strip():
        return default
    methods: set[str] = set()
    for part in value.replace(";", ",").split(","):
        text = part.strip().lower()
        if not text:
            continue
        if text not in METHOD_ALIASES:
            raise ValueError(
                f"méthode de minage inconnue : {part.strip()!r} (attendu laser, abrasion, subsurface, core, planetary)"
            )
        methods.add(METHOD_ALIASES[text])
    return frozenset(methods) or default


def methods_label(methods: frozenset[str] | set[str] | tuple[str, ...] | list[str]) -> str:
    if prose.is_structured():
        labels = tuple(prose.text(METHOD_LABELS[m]) for m in METHODS if m in methods)
        return prose.join(", ", labels) if labels else "?"
    return ", ".join(METHOD_LABELS[m] for m in METHODS if m in methods) or "?"


def _structured_tool_label(rules, signature, lang, *, short, name_of):
    """The opt-in prose branch; the historical method's public branch stays intact."""
    if not signature:
        return prose.text(N_("outil inconnu"))
    parts = []
    for family, size in parse_tool_signature(signature):
        name = name_of(family) if name_of is not None else prose.term("mining_tool", family, lang, short=short)
        parts.append(
            prose.text(
                N_("{0} ({1})"),
                prose.native(name),
                prose.native(prose.text(TOOL_SIZE_LABELS[size]) if size in TOOL_SIZE_LABELS else size),
            )
            if size
            else name
        )
    return prose.join(" + ", parts) if parts else prose.text(N_("outil inconnu"))


def _structured_tool_conflict(rules, signature):
    """Preserve the native family and first-clash order in explicit composition."""
    families = [family for family, _size in parse_tool_signature(signature or "")]
    for family in families:
        tool = rules.tools.get(family)
        if tool is None:
            continue
        clashes = [other for other in tool.conflicts if other in families]
        if clashes:
            names = [prose.term("mining_tool", other, short=True) for other in clashes]
            own = prose.term("mining_tool", family, short=True)
            return prose.text(
                N_("{0} combinée à {1} : perte du bonus de fragments"),
                prose.native(own),
                prose.native(prose.join(", ", names)),
            )
    return None


@dataclass(frozen=True, slots=True)
class VerificationRules:
    """Ce qui compte comme vérification sur place d'après tes journaux (section `[verification]`)."""

    carrier_absence_requires_honk: bool = True
    carrier_absence_min_dwell_seconds: int = 300
    carrier_absence_valid_cycles: int = 1
    # un RES est un point fixe de son anneau : un drop ou un signal vu par toi vaut pour de bon (dix ans)
    res_drop_valid_days: int = 3650
    res_signal_valid_days: int = 3650
    # Maximum delay for attributing a merit award to a sale.
    merits_pairing_seconds: int = 45
    # un don de crédits prend aussi les mérites écrits jusqu'à N secondes avant la mission rendue
    donation_merits_lead_seconds: int = 5
    # et ceux écrits jusqu'à N secondes après elle (dans les deux secondes, mesuré)
    donation_merits_follow_seconds: int = 15
    # une remise (sauvetage, holo-écran, livraison) prend les mérites écrits jusqu'à N secondes après elle
    handin_follow_seconds: int = 3
    # un PowerplayMerits ne s'apparie à une vente que si ses mérites tiennent dans cette bande autour de la loi,
    # celle du niveau sans pénalité : un système pénalisé paie jusqu'à trois fois moins (mesuré à 0,33), un ciblage
    # non relevé et l'avantage d'escadron jusqu'à 1,34 fois plus
    merits_pairing_ratio_low: float = 0.1
    merits_pairing_ratio_high: float = 1.5
    # une prime ne prend des mérites que si le taux qui en découle (crédits par mérite) tient dans cette
    # bande : elle écarte les mérites d'une autre source tombés dans la même seconde
    bounty_rate_min: float = 500.0
    bounty_rate_max: float = 50000.0
    # une prime prend les mérites que sa loi explique au mérite près jusqu'à `bounty_pairing_seconds` après le kill, les
    # autres (rapport au taux déjà vu) jusqu'à `bounty_fallback_seconds` seulement, comme les meurtres
    bounty_pairing_seconds: int = 20
    bounty_fallback_seconds: int = 6
    # une affectation (assignment) : un gain rond, sans source écrite, que rien d'autre n'explique. Ses mérites avant
    # l'avantage d'escadron sont un multiple de `assignment_step`, entre `assignment_min` et `assignment_max` (D195)
    assignment_step: int = 100
    assignment_min: int = 1000
    assignment_max: int = 6000
    # ce qu'une source de mérites peut payer au plus, avantage d'escadron compris : par scan (vaisseau, liaison de
    # données), par holo-écran, par unité livrée, par objet de sauvetage rendu, pour 1 000 cr et par tonne d'une vente,
    # par million donné (`assignment_capacity`). Un gain qui le dépasse n'est pas le sien
    merit_ceilings: dict[str, float] = field(
        default_factory=lambda: {
            "ship_scan": 100.0,
            "datalink_scan": 1500.0,
            "holoscreen": 500.0,
            "power_delivery": 15.0,
            "salvage": 450.0,
            "salvage:wreckagecomponents": 150.0,
            "salvage:occupiedcryopod": 1.0,
            "salvage:damagedescapepod": 1.0,
            "sale_kcr": 3.0,
            "sale_ton": 5.0,
            "donation_million": 150.0,
        }
    )
    # un rendement à l'action se lit en médiane (médiane des actions payées × part payée) quand une seule action pèse
    # plus que cette part de tous les mérites du groupe ; en moyenne sinon
    isolated_gain_share: float = 0.5
    # une prime d'agent de puissance ne prend que des mérites dont l'unité (mérites ÷ poids du rang de la victime)
    # tient dans cette bande : elle écarte le scan de la cible, payé dans la même seconde
    power_kill_unit_min: float = 20.0
    power_kill_unit_max: float = 150.0
    # chez toi, des mérites sans kill écrit sont ceux d'un agent abattu s'ils tombent à cette fraction près sur
    # l'unité du système × le poids d'un rang scanné pendant la visite
    silent_kill_tolerance: float = 0.01
    # marge minimale pour qu'une revente compte comme « forte marge » (fraction du prix d'achat)
    high_profit_margin: float = 0.40
    # « Inonder le marché » : une revente au plus à ce prix la tonne compte, quelle que soit la marge (D172)
    flood_price_max: int = 500
    # Measured baseline merits per tonne for a zero-price flooded-market sale, before squadron and system modifiers.
    # Scale by (1 - price / flood_price_max). Zero denotes the absence of a measured law.
    flood_merits_at_zero: float = 1.8635
    # une suite de kills espacés de moins de N minutes est une même session de chasse (débit horaire)
    bounty_idle_minutes: int = 20
    bounty_min_session_seconds: int = 300
    # une tonne raffinée moins de N secondes après une place libérée soute pleine sort de l'attente de la raffinerie
    refinery_backlog_seconds: float = 1.0
    # une escale quittée avec le jeu (arrêt, chargement, mort) ne dure qu'autant après sa dernière transaction
    # (`mining_loops._stops`)
    stop_after_deal_seconds: float = 120.0
    mining_idle_minutes: int = 30
    prospect_min_asteroids: int = 10
    # a measured presence rate (data/measured_priors.toml) replaces the community prior only when backed by
    # at least this many prospected asteroids
    prior_min_asteroids: int = 100
    # teneur prouvant qu'un drop sur un RES est dans le hotspot : N fois l'a priori de la classe d'anneau
    hotspot_proof_ratio: float = 3.0
    prospect_min_share: float = 0.05
    prospect_min_core_rate: float = 0.02
    # verdict « next » : une autre option doit promettre au moins (1 + marge) fois les mérites par tonne d'ici
    next_margin: float = 0.25
    # marchandise à ignorer dans la raffinerie : mérites par tonne ici sous cette fraction de la meilleure cible
    low_value_ratio: float = 0.25


@dataclass(frozen=True, slots=True)
class RareTradeRule:
    """Dated community modelling assumption, separate from measured mining laws."""

    credits_per_merit: float
    source: str
    source_date: str
    reviewed_at: str


@dataclass(frozen=True, slots=True)
class ScoreRules:
    """Score v1 (section `[score]`) : formule des mérites d'une vente et valeurs par défaut, sourcées.

    Ces valeurs ne servent qu'à défaut de tes propres mesures et donnent la confiance C.
    """

    merits_formula: str = "sqrt"
    merits_coefficient: float | None = None
    # pénalités affichées (« ssp:bfp ») là où le coefficient vaut ; None : sans pénalité. La loi livrée est celle du
    # niveau sans pénalité (« standard:standard ») ; un fichier de règles peut encore la donner à un autre niveau, les
    # rendements et les multiplicateurs se comptent alors par rapport à lui
    merits_coefficient_penalties: str | None = None
    merits_rounding: int = 4
    sale_lot_tons: float | None = None
    tons_per_hour: dict[str, float] = field(default_factory=dict)
    min_session_seconds: int = 600
    min_samples: int = 3
    # panier d'un site : tes N dernières sessions ici (ta façon de raffiner d'aujourd'hui)
    basket_sessions: int = 3
    # débit hors hotspot à défaut de mesure : fraction du débit mesuré en hotspot (None : pas de repli), pour la
    # marchandise de ces sessions hors de son hotspot ; une cible plus rare s'y ramène (`score._plain_presence`)
    plain_rate_share: float | None = None
    # la présence de référence de ce débit quand tes sessions ne la disent pas (classe de leur anneau inconnue, trop
    # peu de sessions) : une cible plus rare s'y ramène, une plus fréquente n'y gagne rien (D200)
    plain_presence: float | None = None
    source: str = ""
    # multiplicateurs indicatifs des pénalités affichées (ssp, bfp -> niveau -> facteur), à défaut de mesures
    penalties: dict[str, dict[str, float]] = field(default_factory=dict)
    penalties_source: str = ""
    # effets Powerplay où les pénalités SSP et BFP pèsent (`[score.penalties] effects`) : la sape seulement
    penalties_effects: tuple[str, ...] = ("undermining",)
    # niveau (« ssp:bfp ») supposé quand ni la SSP ni la BFP d'un système ne sont connues (`[score.penalties]
    # unknown`) : une pénalité inconnue n'est pas « aucune pénalité » ; None : ces systèmes sont comptés sans pénalité
    penalties_unknown: str | None = None
    # la loi mesurée d'une vente de minerai en acquisition (`[score.acquisition]`) : son coefficient (mérites pour
    # 1 000 cr, avant l'avantage d'escadron), l'intervalle que les ventes mesurées laissent, leur date et leur source ;
    # None : l'acquisition suit la loi de la sape ramenée au bonus de l'effet (0 %)
    acquisition_coefficient: float | None = None
    acquisition_interval: tuple[float, float] | None = None
    acquisition_measured_at: str = ""
    acquisition_source: str = ""
    # en acquisition, ce qu'un appui estimé (confiance C, jamais miné) doit promettre de plus qu'un appui mesuré pour
    # passer devant lui (`[score.acquisition] estimate_margin`, choix d'Emerit) : 0 les classe au seul score
    acquisition_estimate_margin: float = 0.0
    rare_trade: RareTradeRule | None = None

    def effect_law(self, activity: str | None) -> float | None:
        """Le coefficient propre à l'effet de la vente quand le fichier de règles en mesure un (l'acquisition,
        mesurée le 2 octobre 2026) ; None : la loi commune (`merits_coefficient`, recalée sur tes ventes de
        déstabilisation) × (1 + bonus de l'effet)."""
        if activity == "acquisition":
            return self.acquisition_coefficient
        return None


@dataclass(frozen=True, slots=True)
class MiningTool:
    """Outil de coupe du minage (section `[mining.tools.<famille>]`), d'après ce que la communauté publie ; son nom
    est un terme du jeu (famille `mining_tool`).

    `bonus_tons` : tonnes de fragments en plus par astéroïde (la salve du Type-11) ; `conflicts` : familles avec
    lesquelles cet outil perd son bonus. Aucun de ces nombres n'entre dans le score : le débit vient de tes sessions.
    """

    bonus_tons: float = 0.0
    fragments_per_minute: float | None = None
    compatible_ships: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    # la méthode de la table des astéroïdes que l'outil permet (`ASTEROID_METHODS`), vide si aucune
    method: str = ""


@dataclass(frozen=True, slots=True)
class MiningRules:
    """Attribution des mérites pour du minerai vendu (section `[powerplay.mining]`), à confirmer par tes ventes."""

    undermining_same_system: bool = True
    # Ore transferred to a fleet carrier loses its eligibility for merits.
    carrier_transfer_keeps_merits: bool = False
    # le minerai que la raffinerie sort une fois amarré ne paie aucun mérite (mesuré, 7 reliquats sur 7)
    station_refined_keeps_merits: bool = False
    # ce qu'elle a traité soute pleine et rend dès qu'une place se libère non plus (mesuré boucle par boucle)
    full_hold_refined_keeps_merits: bool = False
    reinforcement_same_system: bool = True
    acquisition_source_states: tuple[str, ...] = ("Fortified", "Stronghold")
    acquisition_range_ly: dict[str, float] = field(default_factory=lambda: {"Fortified": 20.0, "Stronghold": 30.0})
    sale_checks_source: str = ""


@dataclass(frozen=True, slots=True)
class DroneRules:
    """Limpet cargo space, synthesis, restocking and reconnect rules for mining-loop hold plans."""

    drone_tons: int = 1
    # recette telle que le jeu l'écrit dans `Synthesis` -> drones rendus
    synthesis_yield: dict[str, int] = field(default_factory=lambda: {"Limpet Basic": 4})
    # la recette d'une synthèse à venir, et ses matériaux
    synthesis_recipe: str = "Limpet Basic"
    synthesis_materials: dict[str, int] = field(default_factory=lambda: {"iron": 10, "nickel": 10})
    # services d'une station qui vendent des drones (journaux : « rearm » ; dump Spansh : « Restock »), en minuscules
    rearm_services: tuple[str, ...] = ("rearm", "restock")
    reconnect_flight_seconds: float = 300.0
    source: str = ""

    @property
    def per_synthesis(self) -> int:
        """Drones rendus par une synthèse de la recette retenue (4 pour « Limpet Basic »)."""
        return int(self.synthesis_yield.get(self.synthesis_recipe, 0))

    def sells_drones(self, services: Any) -> bool | None:
        """La station vend-elle des drones ? `services` : la liste de ses services (JSON ou liste) ; None quand ils ne
        sont pas connus."""
        if isinstance(services, str):
            try:
                services = json.loads(services)
            except ValueError:
                return None
        if not isinstance(services, list | tuple) or not services:
            return None
        wanted = set(self.rearm_services)
        return any(str(item).strip().lower() in wanted for item in services)


@dataclass(frozen=True, slots=True)
class RhinoRules:
    """Rhino vehicle capacity, rig yield and collection cadence. Infer active rigs from full collections."""

    # type de véhicule tel que le journal l'écrit (`SRVType`, en minuscules) -> sa soute (t)
    vehicles: dict[str, int] = field(default_factory=lambda: {"mev_rhino": 72})
    max_rigs: int = 6
    rig_chunks: int = 12
    rig_cycle_minutes: float = 5.9
    collection_gap_seconds: float = 10.0
    full_collection_tons: int = 8
    min_collections: int = 3
    # Ore beyond joint ship and vehicle capacity must be discarded when the Rhino docks.
    dock_fits_ship_hold: bool = True
    # Warn as the distance to the furthest deployed rig approaches its range limit.
    rig_range_m: float = 4500.0
    rig_warn_m: float = 3500.0
    rig_alert_m: float = 4200.0
    # un gisement : les récoltes à moins de ce rayon de son centre (« toutes les foreuses dans un rayon de 150m max »)
    deposit_radius_m: float = 150.0
    # une cible d'emplacement vaut pour une sortie du Rhino lancée sur son corps dans les N minutes qui suivent
    sortie_target_minutes: float = 60.0
    source: str = ""
    placement_low_rigs: int = 1
    placement_rank_rigs: float = 2.5
    placement_high_rigs: int = 3

    def rig_level(self, distance_m: float | None) -> str | None:
        """Ce que vaut la distance de toi à ta foreuse la plus lointaine : « alert » au-delà de `rig_alert_m`, « warn »
        au-delà de `rig_warn_m`, None en deçà (ou sans distance)."""
        if distance_m is None:
            return None
        if distance_m > self.rig_alert_m:
            return "alert"
        if distance_m > self.rig_warn_m:
            return "warn"
        return None

    def mines(self, vehicle: str | None) -> bool:
        """Ce véhicule mine-t-il au sol ? (le Scarabée et le Scorpion ne ramassent que des matériaux)"""
        return bool(vehicle) and str(vehicle).strip().lower() in self.vehicles

    def capacity(self, vehicle: str | None) -> int | None:
        """La soute du véhicule (t), None s'il ne mine pas."""
        return self.vehicles.get(str(vehicle or "").strip().lower())

    def rigs(self, gaps_minutes: Sequence[float]) -> int | None:
        """Estimate the number of working rigs from successive full collections. Ignore gaps longer than one rig
        cycle and return no estimate below the minimum collection count. Dividing the cycle length by the mean
        eligible gap accounts for rigs collected in bursts.
        """
        values = [float(g) for g in gaps_minutes if g is not None and float(g) > 0]
        if len(values) + 1 < self.min_collections or not values:
            return None
        paced = [g for g in values if g <= self.rig_cycle_minutes]
        if not paced:
            return 1  # chaque récolte a attendu plus d'un cycle : une foreuse, relevée en retard
        typical = sum(paced) / len(paced)
        return max(1, min(self.max_rigs, round(self.rig_cycle_minutes / typical)))


@dataclass(frozen=True, slots=True)
class MixedHoldClass:
    """Ce qu'un caillou gardé rend et ce que la loi du temps vaut sur une classe d'anneau (`[mining.mixed_hold]`)."""

    tons_per_point: float
    time_scale: float = 1.0


@dataclass(frozen=True, slots=True)
class MixedHoldRules:
    """Calibrated mining time and yield by ring class for mixed-hold recommendations."""

    prospect_seconds: float = 6.7
    kept_seconds: float = 106.0
    ton_seconds: float = 2.6
    min_asteroids: int = 30
    min_gain: float = 0.05
    classes: dict[str, MixedHoldClass] = field(default_factory=dict)
    source: str = ""

    def for_class(self, ring_class: str | None) -> MixedHoldClass | None:
        """La mesure d'une classe d'anneau, None quand elle n'est pas mesurée."""
        return self.classes.get(str(ring_class or ""))


@dataclass(frozen=True, slots=True)
class PowerKillRules:
    """Ce que paie un agent de puissance abattu (section `[powerplay.power_kills]`), mesuré sur tes journaux.

    Sa prime vaut l'unité du système multipliée par le poids de son rang de combat ; en déstabilisation, où l'abattre
    est un meurtre, le crime paie en plus une part fixe de cette unité. L'unité change d'un système à l'autre et se
    mesure sur place : ce fichier ne porte que la forme de la loi, aucun nombre de mérites."""

    # rang de combat tel que le journal l'écrit (`PilotRank`) -> poids
    rank_weights: dict[str, int] = field(default_factory=dict)
    # rangs vus payés ; les autres suivent la même règle sans avoir été mesurés
    measured_ranks: tuple[str, ...] = ()
    # en sape, ce que paie le crime, en fraction de l'unité du système
    crime_share: float = 0.0
    source: str = ""

    legacy_crime_until: str = ""

    def legacy_reward(self, at: str, game_version: str | None = None) -> bool:
        """Prefer the client generation; use the documented transition date for older records."""
        parts = str(game_version or "").split(".")
        if len(parts) >= 2 and all(p.isascii() and p.isdigit() and len(p) <= 3 for p in parts[:2]):
            return tuple(map(int, parts[:2])) < (4, 5)
        return bool(self.legacy_crime_until and at and at[:10] < self.legacy_crime_until)

    def weight(self, rank: str | None) -> int | None:
        """Poids d'un rang de combat, ou None s'il est inconnu."""
        return self.rank_weights.get(rank) if rank else None


PROGRESS_READ = "read"  # progression écrite telle quelle
PROGRESS_DECODED = "decoded"  # progression enroulée sous le plancher, décodée
# écrite au plus bas que le jeu écrive (`lowest_written`) : la vraie progression est au plus celle-là, souvent dessous
PROGRESS_CLAMPED = "clamped"
PROGRESS_RECOMPUTED = (
    "recomputed"  # écrite au plus bas, recalculée depuis les compteurs du cycle (`ControlRules.settle`)
)
PROGRESS_UNREADABLE = "unreadable"  # au-delà de `outlier_progress` et indécodable : écartée, et comptée
PROGRESS_MISSING = "missing"  # pas de progression dans le relevé
# les progressions qui se lisent (le système se juge dessus) ; une progression bornée non recalculée se juge aussi, mais
# comme un majorant : la vraie est au plus celle-là
PROGRESS_KNOWN = (PROGRESS_READ, PROGRESS_DECODED, PROGRESS_RECOMPUTED)
PROGRESS_JUDGED = (*PROGRESS_KNOWN, PROGRESS_CLAMPED)
UINT32 = 2**32  # le jeu écrit une progression négative comme un nombre de points non signé sur 32 bits
CONVERSION_EPSILON = 1e-9  # un gain multiple exact de son taux garde son point malgré l'arrondi flottant du taux


def merits_before_advantage(merits: int | float, advantage: float) -> int | float:
    """Reverse the squadron bonus applied to an integer base award: ceil(award / (1 + advantage)).

    The game floors the base and floors again after applying the bonus. Preserve the unmodified award at zero bonus.
    """
    if advantage <= 0 or merits <= 0:
        return merits
    return math.ceil(float(merits) / (1.0 + advantage) - CONVERSION_EPSILON)


# L'historique des avantages d'escadron (2 octobre 2026) : le jeu n'écrit nulle part quels avantages ton escadron a
# pris ni quand, et une seule configuration, appliquée à tout gain postérieur à ton entrée, réécrivait le passé à chaque
# changement saisi (passer les fragments en principal relisait sans avantage tous tes gains de sape hors des systèmes de
# la faction depuis ton entrée). Chaque période garde donc ses avantages et sa date, dans l'état d'escadron
# (`repo.squadron_state`, clé `history` : liste JSON de périodes `since`, `principal`, `faction_advantage`, `faction`).
SQUADRON_HISTORY_KEY = "history"
SQUADRON_CHANGE_KEYS = ("principal", "faction_advantage", "faction")


@dataclass(frozen=True, slots=True)
class SquadronChange:
    """The existing squadron mutation, detached from its transaction owner."""

    payload: tuple[tuple[str, str], ...]
    merged: tuple[tuple[str, str], ...]
    changed: bool
    since: str
    redate: bool


def plan_squadron_change(current: Mapping[str, str], values: Mapping[str, str], now: datetime) -> SquadronChange:
    """Keep the established date floor and historical-period decisions in one place."""
    payload = {key: str(value or "") for key, value in values.items()}
    changed = any(payload.get(key, current.get(key, "")) != current.get(key, "") for key in SQUADRON_CHANGE_KEYS)
    if changed and not payload.get("changed_at"):
        payload["changed_at"] = iso_utc(now)
    since = payload.get("changed_at") or ""
    joined = current.get("joined_at") or ""
    try:
        if since and joined and parse_timestamp(since) < parse_timestamp(joined):
            since = payload["changed_at"] = joined
    except ValueError:
        since = ""
    merged = {**current, **payload}
    periods = squadron_periods(current)
    redate = not changed and bool(since) and bool(periods) and periods[-1].since != since
    return SquadronChange(tuple(payload.items()), tuple(merged.items()), changed, since, redate)


@dataclass(frozen=True, slots=True)
class SquadronPeriod:
    """Une période d'avantages d'escadron : depuis `since` (horodatage ISO UTC), jusqu'à la suivante. Une période sans
    avantage ferme la précédente (tu as quitté l'escadron, ou il a tout retiré)."""

    since: str
    principal: str = ""
    faction_advantage: str = ""
    faction: str = ""


def _period(entry: Any) -> SquadronPeriod | None:
    if not isinstance(entry, Mapping) or not isinstance(entry.get("since"), str) or not entry["since"]:
        return None
    try:
        parse_timestamp(entry["since"])
    except ValueError:
        return None
    return SquadronPeriod(
        since=str(entry["since"]),
        principal=str(entry.get("principal") or ""),
        faction_advantage=str(entry.get("faction_advantage") or ""),
        faction=str(entry.get("faction") or ""),
    )


def parse_squadron_history(raw: Any) -> tuple[SquadronPeriod, ...]:
    """Les périodes d'un historique (liste JSON, ou déjà décodée), dans l'ordre de leur début ; une entrée illisible
    est ignorée, et à date égale la dernière écrite l'emporte."""
    import json  # import local : seul l'historique se lit en JSON ici

    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw) if raw.strip() else []
        except ValueError:
            data = []
    if not isinstance(data, list):
        return ()
    by_since: dict[str, SquadronPeriod] = {}
    for entry in data:
        period = _period(entry)
        if period is not None:
            by_since[period.since] = period
    return tuple(sorted(by_since.values(), key=lambda p: parse_timestamp(p.since)))


def squadron_periods(state: Mapping[str, str] | None) -> tuple[SquadronPeriod, ...]:
    """Les périodes d'avantages de ton escadron, la plus ancienne d'abord : son historique quand il en a un, sinon une
    seule période, la configuration actuelle depuis ton entrée relevée dans tes journaux (`joined_at`, sinon la date
    saisie) — la lecture d'avant l'historique, inchangée pour un état qui n'en porte pas."""
    if not state:
        return ()
    return _periods(
        str(state.get(SQUADRON_HISTORY_KEY) or ""),
        str(state.get("joined_at") or state.get("changed_at") or ""),
        str(state.get("principal") or ""),
        str(state.get("faction_advantage") or ""),
        str(state.get("faction") or ""),
    )


@lru_cache(maxsize=64)
def _periods(raw: str, since: str, principal: str, faction_advantage: str, faction: str) -> tuple[SquadronPeriod, ...]:
    # mis en cache : chaque gain de chaque table relit l'état d'escadron (dérivation, Bilan, calibrage)
    history = parse_squadron_history(raw) if raw else ()
    if history:
        return history
    if not since or not (principal or faction_advantage):
        return ()
    try:
        parse_timestamp(since)
    except ValueError:
        return ()
    return (SquadronPeriod(since, principal, faction_advantage, faction),)


def squadron_at(state: Mapping[str, str] | None, moment: str | datetime | None) -> SquadronPeriod | None:
    """La période d'avantages qui valait à cet instant, None avant la première (avant ton entrée) ou sans escadron."""
    if moment is None:
        return None
    try:
        at = moment if isinstance(moment, datetime) else parse_timestamp(str(moment))
    except ValueError:
        return None
    found: SquadronPeriod | None = None
    for period in squadron_periods(state):
        if parse_timestamp(period.since) <= at:
            found = period
        else:
            break
    return found


def current_squadron(state: Mapping[str, str] | None) -> SquadronPeriod | None:
    """La configuration d'aujourd'hui : la dernière période de l'historique, sinon les avantages déclarés, datés ou
    non (le score les rend dès qu'ils sont saisis) ; None sans escadron."""
    periods = squadron_periods(state)
    if periods:
        return periods[-1]
    if not state or not (state.get("principal") or state.get("faction_advantage")):
        return None
    return SquadronPeriod(
        str(state.get("joined_at") or state.get("changed_at") or ""),
        str(state.get("principal") or ""),
        str(state.get("faction_advantage") or ""),
        str(state.get("faction") or ""),
    )


def squadron_history_with(
    state: Mapping[str, str] | None,
    since: str,
    principal: str,
    faction_advantage: str,
    faction: str,
) -> list[dict[str, str]]:
    """L'historique après un changement saisi : la période nouvelle commence à `since` et remplace celles qui
    commençaient à partir de là (ton dernier choix vaut depuis sa date) ; les précédentes ne bougent pas. Sans
    historique, la configuration d'avant y entre d'abord, depuis ton entrée (`squadron_periods`)."""
    start = parse_timestamp(since)
    kept = [p for p in squadron_periods(state) if parse_timestamp(p.since) < start]
    kept.append(SquadronPeriod(since, principal, faction_advantage, faction))
    return [
        {"since": p.since, "principal": p.principal, "faction_advantage": p.faction_advantage, "faction": p.faction}
        for p in kept
    ]


def merits_with_advantage(merits: int | float, advantage: float) -> int | float:
    """Apply the squadron merit advantage to an already truncated award, rounding down a second time. This is the
    forward operation of `merits_before_advantage`.
    """
    if advantage <= 0 or merits <= 0:
        return merits
    return math.floor(float(merits) * (1.0 + advantage) + CONVERSION_EPSILON)


@dataclass(frozen=True, slots=True)
class FocusRules:
    """Map a timestamp to a game day and provide thresholds for inferring daily focus from counter changes. The
    configured change hour is provisional until confirmed.
    """

    change_hour_utc: float = 0.0
    change_hour_confirmed: bool = False
    exact_points: float = 3.0
    exact_share: float = 0.001
    merge_windows: int = 3
    strong_windows: int = 2
    lean_share: float = 0.02
    source: str = ""

    def day(self, moment: datetime | str) -> str:
        """Le jour du jeu d'un instant (« 2026-09-23 ») : celui dont la cible du jour vaut à cet instant, de
        `change_hour_utc` à la même heure le lendemain."""
        at = moment if isinstance(moment, datetime) else parse_timestamp(str(moment))
        return (at.astimezone(UTC) - timedelta(hours=self.change_hour_utc)).date().isoformat()

    def day_start(self, day: str) -> datetime:
        """L'instant (UTC) où commence un jour du jeu."""
        return datetime.fromisoformat(day).replace(tzinfo=UTC) + timedelta(hours=self.change_hour_utc)

    @property
    def change_clock(self) -> str:
        """L'heure du changement telle qu'elle s'affiche, heures et minutes (« 00:00 », « 07:30 ») : la même partout,
        celle que `day` applique (une heure fractionnaire ne se tronque pas)."""
        minutes = int(self.change_hour_utc * 60 + 1e-6)
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    def margin(self, predicted: float) -> float:
        """L'écart toléré entre le gain d'un compteur et les points prévus : `exact_points` ou `exact_share` des points
        prévus, le plus grand des deux."""
        return max(self.exact_points, self.exact_share * max(0.0, predicted))


@dataclass(frozen=True, slots=True)
class ControlRules:
    """Contrôle d'un système Powerplay (section `[powerplay.control]`) : bandes, seuils d'acquisition, tick.

    La progression d'un système bouge de (renforcement − déstabilisation) ÷ bande entre deux ticks (mesuré sur EDDN) :
    sa marge avant la chute vaut progression × bande, en points de contrôle (CP). Au tick, le jeu inscrit en plus au
    compteur de déstabilisation l'érosion hebdomadaire (`tick_erosion`), qui n'est pas une déstabilisation ennemie. Sous
    le plancher, le jeu écrit parfois la progression « enroulée » (`wrap_divisors`), et jamais plus bas qu'une borne
    (`lowest_written`) sous laquelle la vraie progression continue : toute progression lue passe par `progress_status`
    (décodage, seul point) et, pour les relevés d'un cycle, par `settle` (recalcul d'une progression bornée depuis les
    compteurs)."""

    bands: dict[str, float] = field(
        default_factory=lambda: {"Exploited": 350_000.0, "Fortified": 650_000.0, "Stronghold": 1_000_000.0}
    )
    conflict_threshold: float = 36_000.0
    # un système inoccupé est en conflit quand au moins ce nombre de puissances, dont la tienne, ont atteint le seuil
    conflict_min_powers: int = 2
    acquisition_threshold: float = 120_000.0
    carry_over_cap: float = 0.25
    decay_floor: float = 0.25
    emergency_defence: float = 0.35
    outlier_progress: float = 1000.0
    # progression négative écrite comme un nombre de points non signé sur 32 bits ÷ un diviseur par état (mesuré) : la
    # valeur écrite moins 2³² ÷ ce diviseur rend la progression ; décodée hors de `wrapped_bounds`, elle reste écartée
    wrap_divisors: dict[str, float] = field(
        default_factory=lambda: {"Exploited": 349_999.0, "Fortified": 650_000.0, "Stronghold": 1_000_000.0}
    )
    wrapped_bounds: tuple[float, float] = (-1.01, 0.001)
    wrap_source: str = ""
    # le plus bas que le jeu écrive sous le plancher, en fraction de la bande de l'état (observé) : la vraie progression
    # continue dessous ; à `clamp_tolerance` près (un pas de flottant 32 bits à la hauteur des valeurs enroulées)
    lowest_written: dict[str, float] = field(
        default_factory=lambda: {"Exploited": 1.0, "Fortified": 0.1346154, "Stronghold": 0.1625}
    )
    clamp_tolerance: float = 0.001
    # ta part d'un compteur ne passe « au-delà de 100 % » qu'au-delà de cette marge : max(points, part du compteur)
    share_tolerance_cp: float = 1.0
    share_tolerance: float = 0.005
    # un relevé de moins de tant de minutes avant l'instant cherché dit le compteur tel quel ; au-delà, il s'interpole
    # jusqu'au relevé suivant (`tracking.counter_at`), et le chemin du tick au premier relevé se dit estimé
    sample_gap_minutes: float = 60.0
    # le jeu inscrit tes points au compteur d'un système avec retard : un gain de moins de tant de minutes peut manquer
    # à un relevé postérieur ; au-delà, un relevé le contient (mesuré, `counter_lag_source`)
    counter_lag_minutes: float = 60.0
    counter_lag_source: str = ""
    # part de la bande au-dessus de `decay_floor` que le jeu inscrit d'un bloc au compteur de sape au tick, par état
    tick_erosion: dict[str, float] = field(
        default_factory=lambda: {"Exploited": 0.0833333, "Fortified": 0.1708333, "Stronghold": 0.2083333}
    )
    tick_erosion_source: str = ""
    source: str = ""

    def band(self, state: str | None) -> float | None:
        """Largeur de la bande d'un état, en CP ; None hors des trois états contrôlés."""
        return self.bands.get(state) if state else None

    @property
    def sample_gap(self) -> timedelta:
        """`sample_gap_minutes` en durée : l'écart au-delà duquel un compteur s'interpole entre deux relevés."""
        return timedelta(minutes=self.sample_gap_minutes)

    @property
    def counter_lag(self) -> timedelta:
        """`counter_lag_minutes` en durée : le retard au plus entre un gain et son inscription au compteur."""
        return timedelta(minutes=self.counter_lag_minutes)

    def wrap_offset(self, state: str | None) -> float | None:
        """Le décalage d'une progression enroulée de cet état : 2³² ÷ son diviseur (12 271,370192 en Exploité)."""
        divisor = self.wrap_divisors.get(state or "")
        return UINT32 / divisor if divisor else None

    @property
    def wrap_offsets(self) -> dict[str, float]:
        """Les décalages de tous les états (`wrap_offset`)."""
        return {state: UINT32 / divisor for state, divisor in self.wrap_divisors.items() if divisor}

    def progress_status(self, state: str | None, raw: float | None) -> tuple[float | None, str]:
        """(progression, sorte) d'une progression telle que le jeu l'écrit : lue telle quelle jusqu'à
        `outlier_progress` bandes (des valeurs de 2 à 15 existent, ce ne sont pas des valeurs enroulées) ; au-delà,
        décodée (valeur − 2³² ÷ diviseur de l'état) quand le résultat tombe dans `wrapped_bounds`, et toujours
        strictement négative (une valeur enroulée l'est par construction), sinon illisible (None). Une progression au
        plus bas que le jeu écrive (`lowest_written`, à `clamp_tolerance` près) est dite bornée : la vraie est au plus
        celle-là (`settle` la recalcule depuis les compteurs). Le décodage est idempotent : une progression déjà
        décodée ressort telle quelle."""
        if raw is None or isinstance(raw, bool):
            return None, PROGRESS_MISSING
        value = float(raw)
        if value != value or value in (float("inf"), float("-inf")):
            return None, PROGRESS_UNREADABLE
        if abs(value) <= self.outlier_progress:
            status = PROGRESS_READ
        else:
            offset, divisor = self.wrap_offset(state), self.wrap_divisors.get(state or "")
            if offset is None or not divisor:
                return None, PROGRESS_UNREADABLE
            value -= offset
            low, high = self.wrapped_bounds
            if not low <= value <= high:
                return None, PROGRESS_UNREADABLE
            # au plancher, le flottant 32 bits (un pas de 0,001 bande à 12 271) peut rendre un décodé positif
            value, status = min(value, -0.5 / divisor), PROGRESS_DECODED
        lowest = self.lowest_progress(state)
        if lowest is not None and abs(value - lowest) <= self.clamp_tolerance:
            return value, PROGRESS_CLAMPED
        return value, status

    def decode_progress(self, state: str | None, raw: float | None) -> float | None:
        """La progression d'un relevé, valeur enroulée décodée ; None absente ou illisible (`progress_status`)."""
        return self.progress_status(state, raw)[0]

    def lowest_progress(self, state: str | None) -> float | None:
        """Le plus bas que le jeu écrive sous le plancher, en fraction de la bande (−0,1625 pour un Défendu) : une
        borne de la valeur écrite, pas de la progression ; None hors des trois états."""
        depth = self.lowest_written.get(state or "")
        return -depth if depth is not None else None

    def settle(
        self, readings: Sequence[tuple[str | None, float | None, float | None, float | None]]
    ) -> list[tuple[float | None, str]]:
        """(progression, sorte) des relevés d'un cycle d'un système, dans l'ordre du temps : (état, progression
        écrite, renforcement, déstabilisation) chacun. Chaque progression passe par `progress_status` ; une progression
        bornée (`PROGRESS_CLAMPED`) se recalcule selon la règle mesurée, depuis le relevé lisible du même état le plus
        proche dans le cycle (le dernier d'avant, sinon le premier d'après) : p₀ + ((R − R₀) − (U − U₀)) ÷ bande, sorte
        `PROGRESS_RECOMPUTED`. Sans un tel relevé, elle reste la borne, un majorant."""
        out = [self.progress_status(state, raw) for state, raw, _r, _u in readings]

        def anchor(index: int, order: Iterable[int]) -> int | None:
            state = readings[index][0]
            for other in order:
                entry = readings[other]
                if out[other][1] in (PROGRESS_READ, PROGRESS_DECODED) and entry[0] == state:
                    if entry[2] is not None and entry[3] is not None:
                        return other
            return None

        for index, (state, _raw, reinforcement, undermining) in enumerate(readings):
            band = self.band(state)
            if out[index][1] != PROGRESS_CLAMPED or band is None or reinforcement is None or undermining is None:
                continue
            found = anchor(index, range(index - 1, -1, -1))
            if found is None:
                found = anchor(index, range(index + 1, len(readings)))
            if found is None:
                continue
            base = out[found][0]
            _state, _raw, r0, u0 = readings[found]
            assert base is not None and r0 is not None and u0 is not None
            moved = (float(reinforcement) - float(r0)) - (float(undermining) - float(u0))
            out[index] = (base + moved / band, PROGRESS_RECOMPUTED)
        return out

    def upper_state(self, state: str | None) -> str | None:
        """L'état du cran suivant (les bandes rangées de la plus étroite à la plus large) ; None au sommet."""
        order = sorted(self.bands, key=lambda name: self.bands[name])
        if state not in order:
            return None
        index = order.index(state)
        return order[index + 1] if index + 1 < len(order) else None

    def lower_state(self, state: str | None) -> str | None:
        """L'état où le système tombe sous son plancher : le cran d'en dessous, « Unoccupied » sous le premier."""
        order = sorted(self.bands, key=lambda name: self.bands[name])
        if state not in order:
            return None
        index = order.index(state)
        return order[index - 1] if index > 0 else "Unoccupied"

    def tick_erosion_cp(
        self, state: str | None, progress: float | None, reinforcement: float, undermining: float
    ) -> float:
        """Érosion hebdomadaire que le jeu a inscrite au compteur de déstabilisation au tick (CP), lue sur un relevé du
        cycle : la progression d'après tick, avant l'érosion, vaut progression + (déstabilisation − renforcement) ÷
        bande ; l'érosion en est la part au-dessus de `decay_floor` (plafonnée à la bande entière) × le taux de l'état,
        jamais plus que le compteur de déstabilisation dont elle fait partie. 0 hors des trois états, sans progression
        connue ou sur un relevé illisible, et sous le plancher du decay ; une progression enroulée est décodée d'abord.
        L'appelant passe la progression jugée du relevé (`settle`) : une progression bornée non recalculée ne dit pas le
        départ du cycle, il passe None."""
        band = self.band(state)
        rate = self.tick_erosion.get(state or "")
        progress = self.decode_progress(state, progress)
        if band is None or not rate or progress is None:
            return 0.0
        start = progress + (undermining - reinforcement) / band
        return min(max(0.0, min(start, 1.0) - self.decay_floor) * rate * band, max(0.0, float(undermining)))


@dataclass(frozen=True, slots=True)
class BgsStrategyRules:
    """Seuils de lecture du BGS de la faction suivie (section `[strategy.bgs]`), hypothèses de travail."""

    margin_alert: float = 0.05
    margin_watch: float = 0.10
    margin_target: float = 0.15
    conflict_floor: float = 0.07
    retreat_threshold: float = 0.025
    retreat_warning: float = 0.04
    expansion_threshold: float = 0.75
    expansion_watch: float = 0.70
    coup_threshold: float = 0.55
    drop_alert: float = 0.03
    takeover_gap: float = 0.10
    history_days: int = 14
    # alerte d'approche (D154) : resserrement minimal de l'écart sur la période, et durée minimale de cette période
    approach_min_closing: float = 0.01
    approach_min_hours: float = 20.0
    # heure du tick BGS d'un système (D156) : lue sur plus d'historique que les tendances
    tick_history_days: int = 30
    election_groups: tuple[tuple[str, ...], ...] = ()
    combat_only: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StrategyRules:
    """Seuils de l'onglet Stratégie (section `[strategy]`), hypothèses de travail tirées des sources communautaires."""

    windows_hours: tuple[int, ...] = (6, 24, 72)
    default_window_hours: int = 24
    stale_hours: float = 24.0
    attack_min_cp: float = 1000.0
    fragile_progress: float = 0.10
    projection_horizon_hours: float = 48.0
    deficit_share: float = 0.02
    effort_scale_cp: float = 20_000.0
    attack_now_max_cp: float = 10_000.0
    fresh_days: float = 7.0
    cards_per_section: int = 6
    race_close_gap: float = 0.25
    dependent_weight: float = 0.5
    faction_weight: float = 1.5
    target_weight: float = 2.0
    target_power_weight: float = 1.5
    state_weights: dict[str, float] = field(
        default_factory=lambda: {"Exploited": 1.0, "Fortified": 2.0, "Stronghold": 3.0}
    )
    bgs: BgsStrategyRules = field(default_factory=BgsStrategyRules)


@dataclass(frozen=True, slots=True)
class Activity:
    """Une activité Powerplay du catalogue (section `[powerplay.activities]`).

    `targets` : les types de cible où elle paie des mérites (acquisition, reinforcement, undermining).
    `needs` : ce que le système doit avoir pour qu'elle soit faisable — `res`, `megaship`, `orbital_port`,
    `settlement`, `market`, `rings`, `station` ; vide, elle se fait n'importe où dans le système.
    `unit` et `rate` : ce qui se compte et combien il en faut pour un mérite ; `rate` à 0 veut dire non mesuré,
    et le score le dit plutôt que d'inventer un chiffre. Son nom est un terme du jeu (`terms.term("activity", key)`,
    sa forme courte avec `short=True`)."""

    key: str = ""
    detail: str = ""
    note: str = ""
    targets: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    unit: str = ""
    rate: float = 0.0
    rate_source: str = ""
    # le taux mesuré dans un effet, bonus de l'effet compris (`rates` : la chasse aux primes, 2 604,5 cr par mérite en
    # acquisition, environ 5 008 en renforcement) ; `rate` reste celui d'une cible neutre, à ramener ailleurs
    effect_rates: tuple[tuple[str, float], ...] = ()
    passive: str = ""
    odyssey: bool = False
    legality: str = ""
    # puissances contre lesquelles l'activité sape malgré son absence de `targets` (les primes contre Delaine)
    undermining_against: tuple[str, ...] = ()
    # face au carrier forteresse d'une autre puissance : « works », elle paie encore ; « blocks », annulée
    stronghold_carrier: str = "blocks"
    # chez la faction suivie (décision 6) : « avoid », écartée de la consigne et de l'effort ; « warn », gardée avec
    # l'avertissement ; vide, rien. Ne vaut que là où l'activité est un crime et où la faction suivie possède ce que
    # l'activité touche (`followed_faction_owner` : « system », la faction qui fait la loi ; « port », celle du port)
    followed_faction: str = ""
    followed_faction_owner: str = "system"
    followed_faction_reason: str = ""  # le motif, « {faction} » prenant le nom de la faction suivie
    followed_faction_source: str = ""
    # en acquisition, ne paie que dans un système en conflit (`acquisition_conflict_only`, marché inondé)
    acquisition_conflict_only: bool = False
    # le compteur que montent les mérites d'une remise, dans le système où tu rends : « system » (le cas ordinaire,
    # celui de l'effet du système) ou « none », aucun (le sauvetage, mesuré : `handin_counter_source`)
    handin_counter: str = "system"
    handin_counter_source: str = ""

    @property
    def works_with_stronghold_carrier(self) -> bool:
        return self.stronghold_carrier == "works"

    def rate_for(self, effect: str | None) -> float | None:
        """Le taux mesuré de l'activité dans cet effet (`effect_rates`), bonus de l'effet compris ; None sans mesure."""
        return next((rate for key, rate in self.effect_rates if key == effect), None)

    def is_crime(self, pp_activity: str | None) -> bool:
        """L'activité est-elle un crime pour ce type de cible ? Toujours si elle est illégale ; en déstabilisation et en
        acquisition si elle n'est légale que chez ta puissance (« reinforcement_only ») ; un effet inconnu ne dit
        rien."""
        if self.legality == "illegal":
            return True
        return self.legality == "reinforcement_only" and pp_activity in ("undermining", "acquisition")

    def followed_conduct(self, pp_activity: str | None, *, system: bool, port: bool) -> str:
        """Ce que la règle de la faction suivie fait de l'activité ici : « avoid », « warn » ou "" (rien), pour une
        activité qui se fait pour ce type de cible et y est un crime. `system` : la faction suivie contrôle le système ;
        `port` : elle possède les ports orbitaux connus du système."""
        target_warning = self.legality == "power_war" and pp_activity in ("undermining", "acquisition")
        if (
            not self.followed_faction
            or pp_activity not in self.targets
            or not (target_warning or self.is_crime(pp_activity))
        ):
            return ""
        owned = port if self.followed_faction_owner == "port" else system
        return self.followed_faction if owned else ""

    def followed_reason(self, faction: str) -> str:
        """Le motif de la règle pour cette faction : « les victimes seraient la police ou les vaisseaux de L.Y.S »."""
        return self.followed_faction_reason.replace("{faction}", faction)

    def target_rule_field(self, pp_activity: str | None, target_power: str | None) -> str | None:
        """Name the decisive field only when the catalogue and target contain its inputs."""
        if not pp_activity:
            return None
        if pp_activity == "undermining" and self.undermining_against and pp_activity not in self.targets:
            return "undermining_against" if target_power else None
        return "targets" if self.targets else None

    def pays(self, pp_activity: str | None, target_power: str | None = None) -> bool:
        """L'activité rapporte-t-elle des mérites pour ce type de cible ?

        Les exceptions par puissance visée comptent : la chasse aux primes ne déstabilise que chez Archon Delaine.
        """
        if not pp_activity:
            return False
        if pp_activity in self.targets:
            return True
        if pp_activity != "undermining" or not target_power:
            return False
        return str(canonical_power(target_power) or target_power) in self.undermining_against


@dataclass(frozen=True, slots=True)
class LoopRules:
    """Boucles de puissance (section `[powerplay.loops]`) : transporter des marchandises Powerplay et inonder le marché,
    chiffrés sur une boucle départ ⇄ cible. Chaque valeur ne sert qu'à défaut de tes journaux (confiance C) ; les
    valeurs par défaut sont celles du fichier."""

    # une boucle plus longue n'en est pas une : une pause, un détour
    loop_max_minutes: float = 60.0
    # valeur d'une unité livrée hors bonus d'effet (après le ×4 de novembre 2024, relevés de joueurs)
    unit_merits: float = 6.0
    unit_source: str = ""
    # le jeu tronque les mérites d'une livraison : deux livraisons au même taux s'accordent à ce nombre de mérites près
    rounding_merits: float = 1.0
    # états des systèmes de ta puissance d'où partent les marchandises, par effet ; la capitale en fait-elle partie ?
    origins: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "undermining": ("Stronghold",),
            "reinforcement": ("Stronghold",),
            "acquisition": ("Fortified", "Stronghold"),
        }
    )
    from_headquarters: bool = True
    # quota : unités par fenêtre, table communautaire par paliers (rang -> unités), un cran tous les N rangs au-delà
    quota_window_minutes: float = 30.0
    quota_step_units: int = 15
    quota_step_ranks: int = 6
    quota_tiers: tuple[tuple[int, int], ...] = ((1, 15), (100, 250), (193, 500))
    quota_source: str = ""
    # contre quelle puissance et dans quel effet la loi du marché inondé (`[verification] flood_merits_at_zero`) a été
    # mesurée : ailleurs, elle se ramène à la vulnérabilité et au bonus de la cible
    flood_law_power: str = "Li Yong-Rui"
    flood_law_effect: str = "undermining"
    # départs examinés pour le marché inondé seul : les systèmes de ta puissance les plus proches de la cible
    flood_origin_candidates: int = 5

    def quota(self, rank: int | None) -> int | None:
        """Unités par fenêtre au rang `rank` d'après la table : le dernier palier atteint, plus un cran de
        `quota_step_units` tous les `quota_step_ranks` rangs au-delà, sans passer le palier suivant ; None sans rang."""
        if rank is None or not self.quota_tiers:
            return None
        reached = [tier for tier in self.quota_tiers if tier[0] <= rank]
        if not reached:
            return self.quota_tiers[0][1]
        base_rank, base_units = reached[-1]
        value = base_units + (rank - base_rank) // max(1, self.quota_step_ranks) * self.quota_step_units
        following = next((units for tier_rank, units in self.quota_tiers if tier_rank > rank), None)
        return min(value, following) if following is not None else value


@dataclass(frozen=True, slots=True)
class SquadronAdvantage:
    """Un avantage d'escadron (section `[squadron.advantages]`), tel que le panneau du jeu le présente.

    `effect` : ce qu'Emerit sait en faire — « fragments » multiplie le débit de minage (mesuré au laser par la
    communauté, là où l'on extrait), « merits » les mérites d'un gain ; vide, l'avantage n'entre pas dans le score.
    `faction` : il peut être pris comme avantage de faction, valable dans les seuls systèmes tenus par ta faction.
    `control_points` : un avantage de mérites compte-t-il aussi dans les points de contrôle d'un système ? Non pour
    « Points de distinction Powerplay +10 % » (mesuré) : la conversion des mérites en points le retire
    (`GameRules.squadron_bonus`). Son nom, celui du panneau, est un terme du jeu (`terms.term("squadron_advantage",
    key)`)."""

    key: str = ""
    detail: str = ""
    # le même détail en anglais, pour l'interface anglaise (Emerit : ni le panneau ni un client ne le donnent)
    detail_en: str = ""
    effect: str = ""
    value: float = 0.0
    faction: bool = False
    control_points: bool = True
    # part retirée d'un coût (« Drones basiques : -50 % » : les matériaux d'une synthèse de drones) ; aucun score n'en
    # dépend, l'estimation des drones d'une boucle la dit (`emerit.mining_loops`)
    discount: float = 0.0


@dataclass(frozen=True, slots=True)
class PriceDecay:
    """Ce que vaut un prix relevé, N heures plus tard (table mesurée `data/price_decay.toml`).

    Un prix dopé (au moins `boosted_level` fois le prix moyen galactique) vient d'un état BGS qui finit : mesuré
    sur les fenêtres où le prix est confirmé, il tient trois jours, puis la médiane tombe à 0,63 au bout d'une
    semaine. Un prix ordinaire ne bouge pas. `factor` interpole entre les paliers mesurés et prolonge le dernier.
    """

    levels: dict[str, list[tuple[int, float, int]]] = field(default_factory=dict)
    measured: str = ""
    observations: int = 0
    min_samples: int = 200
    boosted_level: float = 2.0
    collapsed_level: float = 0.5

    def level(self, price: float, mean: float) -> str:
        if mean <= 0:
            return "ordinary"
        if price >= self.boosted_level * mean:
            return "boosted"
        return "collapsed" if price < self.collapsed_level * mean else "ordinary"

    def factor(self, price: float, mean: float | None, age_hours: float | None) -> tuple[float, int] | None:
        """(part du prix qui reste, palier mesuré en heures) ; None sans mesure ou sans âge connu."""
        if not mean or age_hours is None or age_hours < 0:
            return None
        steps = self.levels.get(self.level(price, float(mean)))
        if not steps:
            return None
        previous_hours, previous_value = 0.0, 1.0
        for hours, value, _count in steps:
            if age_hours <= hours:
                if hours == previous_hours:
                    return round(value, 3), int(hours)
                share = (age_hours - previous_hours) / (hours - previous_hours)
                return round(previous_value + share * (value - previous_value), 3), int(hours)
            previous_hours, previous_value = float(hours), float(value)
        return round(previous_value, 3), int(previous_hours)


@dataclass(frozen=True, slots=True)
class HotspotRings:
    """Observed distributions of commodity hotspots by ring class, from surface-scanner ring surveys in
    data/hotspot_rings.toml. Use these frequencies when a body-level report leaves multiple possible rings. A
    ring compatible with the mining method is only one possible location.
    """

    mixed: dict[str, dict[str, int]] = field(default_factory=dict)
    anywhere: dict[str, dict[str, int]] = field(default_factory=dict)
    measured: str = ""
    rings: int = 0
    min_samples: int = 50

    def share(self, commodity: str, wanted: str | None, present: Sequence[str | None]) -> float | None:
        """Probabilité mesurée que le hotspot soit sur la classe `wanted`, parmi les classes `present` du corps.

        1 quand le corps n'offre que cette classe ; None sans mesure suffisante (l'attribution reste sans poids).
        """
        classes = [c for c in dict.fromkeys(present) if c]
        if not wanted or wanted not in classes:
            return None
        if len(classes) == 1:
            return 1.0
        for table in (self.mixed, self.anywhere):
            counts = table.get(commodity) or {}
            total = sum(int(counts.get(c, 0)) for c in classes)
            if total >= self.min_samples:
                return round(int(counts.get(wanted, 0)) / total, 3)
        return None


@dataclass(frozen=True, slots=True)
class MeasuredPriors:
    """Measured mining priors (`data/measured_priors.toml`, decision D164): per commodity and ring class, how many
    prospected asteroids were counted and which share contained the commodity, without (`frequency`) and with
    (`hotspot_frequency`) a hotspot of it on the ring; and `hotspots`, the ring classes where hotspots of each
    commodity were observed by DSS scans. Rates are (n, rate) pairs."""

    frequency: dict[str, dict[str, tuple[int, float]]] = field(default_factory=dict)
    hotspot_frequency: dict[str, dict[str, tuple[int, float]]] = field(default_factory=dict)
    hotspots: dict[str, dict[str, int]] = field(default_factory=dict)
    measured: str = ""
    asteroids: int = 0

    def rate(self, commodity: str, ring_class: str | None, minimum: int, hotspot: bool = False) -> float | None:
        """The measured rate when at least `minimum` asteroids back it, else None."""
        if ring_class is None:
            return None
        table = self.hotspot_frequency if hotspot else self.frequency
        entry = table.get(commodity, {}).get(ring_class)
        if entry is None or entry[0] < minimum:
            return None
        return entry[1]


@dataclass(frozen=True, slots=True)
class DownwardPrice:
    """Price ratio and upper bid supported by the same set of observations."""

    ratio: float
    upper: float
    combined: bool = False


@dataclass(frozen=True, slots=True)
class StatePrices:
    """Prix d'un minerai selon l'état BGS de la faction qui contrôle la station.

    `ratios` (table mesurée `data/state_prices.toml`) : marchandise -> état -> médiane du rapport prix de vente /
    prix moyen galactique ; `means` : prix moyens du jour de la mesure, en repli. Seuils de `[market]` : un état
    « effondre » les prix sous `collapse` × le niveau sans état (Infrastructure Failure : ~0,10 contre ~1,03 pour
    le platine), les « monte » au-dessus de `boost` × ce niveau (Boom : 3,8) ; un prix relevé sous un autre état
    peut garder sa valeur si elle reste compatible avec les prix mesurés sous l’état actuel.
    """

    ratios: dict[str, dict[str, float]] = field(default_factory=dict)
    means: dict[str, int] = field(default_factory=dict)
    measured: str = ""
    observations: int = 0
    margin: float = 1.15
    collapse: float = 0.5
    boost: float = 1.3
    # Prefer a newer bid unless the same port witnessed a measured change of price regime after confirmation.
    min_age_hours: float = 24.0
    # minutes pour qu'une station reconstitue la demande qu'une vente lui a prise (mesuré)
    demand_refill_minutes: float = 25.0
    # A positive bid can buy a full hold regardless of displayed demand.
    demand_limits_sale: bool = False
    # une station sœur (même système, même faction, même état) donne son prix à une station au relevé plus vieux
    # quand les deux achètent la marchandise à ce palier de demande au moins (`[market] sibling_min_bracket`)
    sibling_min_bracket: int = 2
    sale_notes: dict[str, str] = field(default_factory=dict)
    upper_ratios: dict[str, dict[str, float]] = field(default_factory=dict)
    combined_bids: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)

    def expected(self, commodity: str, states: Sequence[str], *, complete: bool) -> tuple[float, str] | None:
        """Rapport prix / moyenne galactique attendu sous `states`, et l'état qui le fixe ; None sans mesure.

        Un état qui effondre les prix l'emporte sur tout autre ; sinon, pour une liste complète (tous les états
        actifs de la faction, lus au saut dans le système), l'état qui monte le plus les prix, à défaut le niveau
        sans état. Une liste incomplète (le seul état qu'affiche un amarrage) ne renseigne que sur l'effondrement,
        sauf « None » qui dit qu'aucun état n'est actif.
        """
        table = self.ratios.get(commodity)
        if not table or "None" not in table:
            return None
        neutral = table["None"]
        wanted = bgs_states(states)
        if not wanted or wanted == ["None"]:
            return (neutral, "None") if complete else None
        known = [(table[s], s) for s in wanted if s in table and s != "None"]
        collapses = [(ratio, state) for ratio, state in known if ratio < neutral * self.collapse]
        if collapses:
            return min(collapses)
        if not complete or any(state not in table for state in wanted):
            return None
        boosts = [(ratio, state) for ratio, state in known if ratio > neutral * self.boost]
        if boosts:
            return max(boosts)
        return neutral, "None"

    def upper_bid(self, commodity: str, states: Sequence[str], regime: str, mean: int) -> float | None:
        """Upper bid compatible with a supported regime before a downward estimate is justified."""
        model = self.downward_price(commodity, states, regime, mean)
        return model.upper if model is not None else None

    def downward_price(self, commodity: str, states: Sequence[str], regime: str, mean: int) -> DownwardPrice | None:
        """Only replace a high bid when both the predicted bid and its upper bound are supported."""
        medians = self.ratios[commodity]
        ratio = medians[regime]
        expected = round(mean * ratio)
        if ratio < medians["None"] * self.collapse:
            return DownwardPrice(ratio, expected * self.margin)
        active = set(bgs_states(states)) - {"None"}
        if len(active) > 1 and sum(medians.get(key, 0) > medians["None"] * self.boost for key in active) >= 2:
            # Separate medians and percentiles do not measure two simultaneous price increases.
            sample = self.combined_bids.get(",".join(sorted(active)), {}).get(commodity)
            if sample is None:
                return None
            combined_ratio, combined_upper = sample
            return DownwardPrice(combined_ratio, mean * combined_upper * self.margin, combined=True)
        upper = self.upper_ratios.get(commodity, {})
        relevant = {regime, *active}
        if not relevant.issubset(upper):
            return None
        return DownwardPrice(ratio, max(expected, mean * max(upper[key] for key in relevant)) * self.margin)


@dataclass(frozen=True, slots=True)
class CombatRules:
    """Bounded combat history and positively identified technical module families."""

    history_days: int = 90
    max_events: int = 50_000
    max_association_links: int = 100_000
    max_payload_bytes: int = 1_048_576
    max_total_payload_bytes: int = 33_554_432
    max_counter_block_events: int = 1_000
    cz_type_prefixes: tuple[str, ...] = ()
    weapon_families: tuple[str, ...] = ()
    nonweapon_families: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BgsGoalClaim:
    """A dated source claim whose scope and confirmation remain explicit."""

    id: str
    source_id: str
    url: str
    published_on: str
    read_on: str
    status: str
    locator: str
    scope_limit: str
    value: float | None = None
    comparison: str = ""
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class StateKnowledge:
    """Capabilities for one technical state key, without client display words."""

    key: str
    knowledge: str = "insufficient"
    dimension: str = "unknown"
    favor: bool = False
    resolve: bool = False
    favor_direction: int = 0
    action_ids: tuple[str, ...] = ()
    claim_ids: tuple[str, ...] = ()
    reason_ids: tuple[str, ...] = ()
    conflict_type: str | None = None
    continued_support_state: str | None = None

    def __post_init__(self) -> None:
        for name in ("action_ids", "claim_ids", "reason_ids"):
            object.__setattr__(self, name, tuple(getattr(self, name)))


@dataclass(frozen=True, slots=True)
class BgsGoalActionRule:
    """A directional proposal with mandatory attribution and evidence conditions."""

    id: str
    dimension: str
    direction: int
    beneficiary_role: str
    victim_role: str
    requires: tuple[str, ...]
    claim_ids: tuple[str, ...]
    message_id: str
    warning_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("requires", "claim_ids", "warning_ids"):
            object.__setattr__(self, name, tuple(getattr(self, name)))


@dataclass(frozen=True, slots=True)
class BgsGoalRules:
    """Immutable BGS goal data; an absent rulebook grants no capabilities."""

    version: int = 0
    state_family: str = ""
    modes: tuple[str, ...] = ()
    stale_hours: float | None = None
    warning_margin: float | None = None
    claims: tuple[BgsGoalClaim, ...] = ()
    states: tuple[StateKnowledge, ...] = ()
    actions: tuple[BgsGoalActionRule, ...] = ()
    stamp: str = ""

    def __post_init__(self) -> None:
        for name in ("modes", "claims", "states", "actions"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    def state(self, key: str) -> StateKnowledge:
        """Return the exact state's knowledge or an observation-only fallback."""
        return next((row for row in self.states if row.key == key), StateKnowledge(key))

    def claim(self, id: str) -> BgsGoalClaim | None:
        return next((row for row in self.claims if row.id == id), None)

    def action(self, id: str) -> BgsGoalActionRule | None:
        return next((row for row in self.actions if row.id == id), None)

    def conflict_state(self, typekey: str) -> StateKnowledge | None:
        """Resolve a received conflict type through sourced data, not display words."""
        return next((row for row in self.states if row.conflict_type == typekey), None)


@dataclass(frozen=True, slots=True)
class ProspectingSurvey:
    """Conditional deposit counts, never probabilities of finding a mineral or rig counts."""

    commodity: str
    body_class: str
    volcanism: str
    median_deposits: int
    locations: int
    bodies: int
    nonvolcanic_median: int
    nonvolcanic_locations: int
    nonvolcanic_bodies: int


@dataclass(frozen=True, slots=True)
class GameRules:
    schema_version: int
    reference_date: str
    hostile_states: tuple[str, ...]
    headquarters: dict[str, str]
    exclude_stronghold_carrier: bool
    # minage sur astéroïdes : marchandise -> classe d'anneau -> méthodes disponibles
    asteroid: dict[str, dict[str, tuple[str, ...]]]
    frequency: dict[str, dict[str, float]]
    hotspots: frozenset[str]
    gal_avg: dict[str, int]
    # minage planétaire (Rhino) : marchandise -> classes de corps posables
    planetary: dict[str, tuple[str, ...]]
    res_levels: dict[str, str]
    prospecting: tuple[ProspectingSurvey, ...] = ()
    # les carriers forteresses ne se déploient qu'en système Stronghold : ailleurs, la vérification est sans objet
    carrier_only_in_stronghold: bool = True
    # un carrier n'est normalement pas placé si un autre de la même puissance est plus proche que
    # cette distance : un Stronghold voisin d'un carrier connu n'en porte probablement pas
    carrier_min_spacing_ly: float = 30.0
    # part des Strongholds qui portent un carrier (ordre de grandeur historique)
    carrier_stronghold_share: float = 0.25
    # états qui font ligne de front pour ta puissance (BFP) : Fortified et Stronghold, pas Exploited
    frontline_states: tuple[str, ...] = ("Fortified", "Stronghold")
    # mérites nécessaires à un point du compteur de sape d'un système (mesuré : 4,6)
    merits_per_control_point: float = 4.6
    sources: dict[str, str] = field(default_factory=dict)
    # Methods admitted as prospects without an independent observation of the individual tool.
    unverified_methods: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    verification: VerificationRules = field(default_factory=VerificationRules)
    score: ScoreRules = field(default_factory=ScoreRules)
    # bonus de mérites par puissance et activité (fraction, 0.15 = +15 %), section [powerplay.bonuses]
    bonuses: dict[str, dict[str, float]] = field(default_factory=dict)
    # règles d'attribution des mérites pour du minerai vendu, section [powerplay.mining]
    mining_rules: MiningRules = field(default_factory=MiningRules)
    # drones de minage, section [mining.drones] : place en soute, synthèse, réarmement (2 octobre 2026)
    drones: DroneRules = field(default_factory=DroneRules)
    # minage au sol au Rhino, section [mining.rhino] : soute du véhicule, foreuses, récoltes (4 octobre 2026)
    rhino: RhinoRules = field(default_factory=RhinoRules)
    # soute mêlée conseillée, section [mining.mixed_hold] : loi du temps, rendement par classe d'anneau (5 octobre 2026)
    mixed_hold: MixedHoldRules = field(default_factory=MixedHoldRules)
    # bonus de fragments près d'un RES, par niveau (fraction), section [res_yield] : affiché, non compté
    res_yield: dict[str, float] = field(default_factory=dict)
    # outils de coupe du minage, section [mining.tools] : famille -> ce qu'on en publie
    tools: dict[str, MiningTool] = field(default_factory=dict)
    hull_pads: dict[str, str] = field(default_factory=dict)
    mining_vehicle_hangars: dict[str, tuple[str, ...]] = field(default_factory=dict)
    mining_refits: dict[str, tuple[tuple[str, int], ...]] = field(default_factory=dict)
    # activités de sape auxquelles chaque puissance est vulnérable dans ses systèmes, et multiplicateur des
    # mérites qu'elles rapportent alors, section [powerplay.vulnerabilities]
    vulnerabilities: dict[str, tuple[str, ...]] = field(default_factory=dict)
    vulnerability_multiplier: float = 1.0
    # éthos : activité -> type d'activité Powerplay -> puissances qui la favorisent pour leurs engagés, et
    # multiplicateur des mérites, section [powerplay.ethos]
    ethos_powers: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    ethos_multiplier: float = 1.0
    # prix des minerais selon l'état BGS de la faction de la station, table mesurée et seuils de [market]
    state_prices: StatePrices = field(default_factory=StatePrices)
    # classe d'anneau qui porte le hotspot d'une marchandise, table mesurée : pondère un relevé par corps
    hotspot_rings: HotspotRings = field(default_factory=HotspotRings)
    # Mineral occurrence from aggregated prospect readings (data/measured_priors.toml).
    measured_priors: MeasuredPriors = field(default_factory=MeasuredPriors)
    # usure d'un prix relevé avec son âge, table mesurée : pondère un prix dopé qui a vieilli
    price_decay: PriceDecay = field(default_factory=PriceDecay)
    # avantages d'escadron (section [squadron.advantages]) : deux d'entre eux entrent dans le score
    squadron: dict[str, SquadronAdvantage] = field(default_factory=dict)
    # catalogue des activités Powerplay (section [powerplay.activities]) : ce qui rapporte des mérites et où
    activities: dict[str, Activity] = field(default_factory=dict)
    # la réserve qui accompagne la règle de la faction suivie (section [powerplay.followed_faction])
    followed_faction_note: str = ""
    # loi des agents de puissance abattus, section [powerplay.power_kills] : poids des rangs, part du crime
    power_kills: PowerKillRules = field(default_factory=PowerKillRules)
    # contrôle d'un système (bandes, seuils, tick), section [powerplay.control] ; seuils de l'onglet Stratégie
    control: ControlRules = field(default_factory=ControlRules)
    strategy: StrategyRules = field(default_factory=StrategyRules)
    # boucles de puissance (transport de marchandises Powerplay, marché inondé), section [powerplay.loops]
    loops: LoopRules = field(default_factory=LoopRules)
    # la cible du jour : l'heure où elle change, les seuils du ciblage déduit des compteurs, section [powerplay.focus]
    focus: FocusRules = field(default_factory=FocusRules)
    combat: CombatRules = field(default_factory=CombatRules)
    bgs_goals: BgsGoalRules = field(default_factory=BgsGoalRules)
    criminal_port_governments: tuple[str, ...] = ()
    lawful_port_governments: tuple[str, ...] = ()
    pledge_cooldown_days: tuple[int, int] | None = None

    # --- Powerplay ---------------------------------------------------------------------------------------

    def bonus(self, power: str | None, activity: str | None) -> float:
        """Bonus de mérites (fraction) de `power` pour `activity` : celui de sa section, sinon celui de toutes les
        puissances (« * »), sinon 0."""
        if not power or not activity:
            return 0.0
        own = self.bonuses.get(str(canonical_power(power) or power), {})
        if activity in own:
            return float(own[activity])
        return float(self.bonuses.get("*", {}).get(activity, 0.0))

    def ethos(self, power: str | None, pp_activity: str | None, activity: str = MINING_ACTIVITY) -> float:
        """Multiplicateur d'éthos : `activity` est-elle une activité favorisée par `power`, ta puissance, pour ce type
        d'activité Powerplay (undermining, reinforcement, acquisition) ? 1.0 sinon."""
        if not power or not pp_activity:
            return 1.0
        favoured = self.ethos_powers.get(activity, {}).get(pp_activity, ())
        return self.ethos_multiplier if str(canonical_power(power) or power) in favoured else 1.0

    def penalties_apply(self, pp_activity: str | None) -> bool:
        """Les pénalités SSP et BFP pèsent-elles sur cet effet ? En déstabilisation seulement (`[score.penalties]
        effects`) ; un effet inconnu (état Powerplay manquant) ne permet pas de les dire sans objet."""
        return pp_activity is None or pp_activity in self.score.penalties_effects

    def carrier_proof_activities(self) -> list[Activity]:
        """Activités qui paient encore malgré le carrier forteresse d'une autre puissance, dans l'ordre du catalogue."""
        return [a for a in self.activities.values() if a.works_with_stronghold_carrier]

    def activities_for(self, pp_activity: str | None, target_power: str | None = None) -> list[Activity]:
        """Activités qui paient des mérites pour ce type de cible, dans l'ordre du catalogue."""
        return [a for a in self.activities.values() if a.pays(pp_activity, target_power)]

    def followed_conduct(self, pp_activity: str | None, *, system: bool, port: bool) -> dict[str, str]:
        """La règle de la faction suivie ici (décision 6), activité par activité : clé -> « avoid » ou « warn », pour
        les seules activités qu'elle touche. `system` : la faction suivie contrôle le système ; `port` : elle possède
        ses ports orbitaux connus."""
        out: dict[str, str] = {}
        for key, activity in self.activities.items():
            conduct = activity.followed_conduct(pp_activity, system=system, port=port)
            if conduct:
                out[key] = conduct
        return out

    def vulnerable(self, target_power: str | None, activity: str = MINING_ACTIVITY) -> bool:
        """Vrai si `target_power`, qui contrôle le système visé, est vulnérable à cette activité de déstabilisation."""
        if not target_power:
            return False
        return activity in self.vulnerabilities.get(str(canonical_power(target_power) or target_power), ())

    def vulnerability(self, target_power: str | None, activity: str = MINING_ACTIVITY) -> float:
        """Multiplicateur des mérites de déstabilisation contre `target_power` pour cette activité : 1.0 sans
        vulnérabilité.

        Pour la vente de minerai, seule Zemina Torval l'est (liste communautaire) : ×1,5, mesuré exactement sur
        tes ventes. Ne vaut qu'en Undermining, à l'appelant de le vérifier.
        """
        return self.vulnerability_multiplier if self.vulnerable(target_power, activity) else 1.0

    def base_merits_per_control_point(self) -> float:
        """Mérites par point de contrôle avant bonus : les 4,6 mesurés en déstabilisation valent 4 × (1 + 15 %)."""
        return self.merits_per_control_point / (1.0 + self.bonus("*", "undermining"))

    def merits_per_cp(
        self, activity: str, *, emergency: bool = False, squadron: float = 0.0, focus: float = 0.0
    ) -> float:
        """Return merits per control point for a Powerplay effect. Use the configured effect factors, including the
        assumed additive emergency-defence adjustment. Apply the squadron and observed focused-undermining
        bonuses to merits. Vulnerability affects merits and points together and leaves their ratio unchanged.
        The off-ethos ratio has not been measured.
        """
        if activity == "undermining":
            rate = self.merits_per_control_point
            if focus > 0:
                general = self.bonus("*", "undermining")
                rate *= (1.0 + general + focus) / (1.0 + general)
        else:
            share = self.bonus("*", activity)
            if activity == "reinforcement" and emergency:
                share += self.control.emergency_defence
            rate = self.base_merits_per_control_point() * (1.0 + share)
        return rate * (1.0 + max(0.0, squadron))

    def control_points(self, merits: int | float | None, *, squadron: float = 0.0, focus: float = 0.0) -> int | None:
        """Points de déstabilisation qu'apportent `merits` au compteur d'un système : le seul point de conversion, gain
        par gain.

        Mesuré sur tes relevés : chaque événement de mérites apporte floor(mérites / 4,6) points, vulnérabilité ×1,5
        comprise ; après ton entrée dans un escadron dont l'avantage majore les mérites (`squadron`, 0,10),
        floor(mérites / 5,06) ; dans la cible du jour de ta puissance (`focus`, 0,25), floor(mérites / 6,16) avec
        l'escadron. C'est pour cela que le compteur d'un système ne ressemble jamais aux mérites gagnés.
        """
        rate = self.merits_per_cp("undermining", squadron=squadron, focus=focus)
        if not merits or rate <= 0:
            return None
        # la partie entière du quotient juste : en flottant, 6,16 vaut 6,160000000000001, et 61 600 ÷ 6,16 tombait à
        # 9 999 au lieu de 10 000 ; l'écart retenu est sans commune mesure avec un mérite (1e-9 point)
        return int(float(merits) / rate + CONVERSION_EPSILON)

    def focus_bonus(self, power: str | None, focused: bool) -> float:
        """Le bonus de la cible du jour de ta puissance (Focused Undermining, fraction : 0,25) pour un gain de
        déstabilisation dans un système que tu as relevé ciblé ce jour du jeu (`system_focus`, `FocusRules.day`) ; 0
        sinon."""
        return self.bonus(power, "focused_undermining") if focused and power else 0.0

    def squadron_bonus(
        self, state: Mapping[str, str] | None, moment: str | datetime | None, *, system_faction: str | None = None
    ) -> float:
        """Return the squadron merit bonus that did not increase control points on the given date. Use the dated
        membership and benefit settings. Return zero outside membership and for a benefit that also contributes
        to control points.
        """
        return self._squadron_merits(state, moment, system_faction, counted_in_points=False)

    def merit_advantage(
        self, state: Mapping[str, str] | None, moment: str | datetime | None, *, system_faction: str | None = None
    ) -> float:
        """Ce que ton escadron ajoute aux mérites d'un gain fait à cet instant (fraction : 0,10 = +10 %), qu'il compte
        ou non dans les points de contrôle : l'avantage principal partout, l'avantage de faction dans les systèmes que
        tient la faction de l'escadron, à partir de ton entrée dans l'escadron (`joined_at`, sinon la date saisie).

        Calibration removes the advantage that applied at each transaction, before the score applies the current one.
        """
        return self._squadron_merits(state, moment, system_faction, counted_in_points=None)

    def _squadron_merits(
        self,
        state: Mapping[str, str] | None,
        moment: str | datetime | None,
        system_faction: str | None,
        *,
        counted_in_points: bool | None,
    ) -> float:
        """Somme des avantages d'escadron de mérites actifs à cet instant dans ce système ; `counted_in_points` : None
        les prend tous, False les seuls qui ne comptent pas dans les points de contrôle. Les avantages sont ceux de la
        période qui valait alors (`squadron_at`) : un changement saisi ne réécrit pas les gains d'avant sa date."""
        return self._squadron_effect(state, moment, system_faction, "merits", counted_in_points)

    def fragments_advantage(
        self, state: Mapping[str, str] | None, moment: str | datetime | None, *, system_faction: str | None = None
    ) -> float:
        """Return the squadron fragment advantage during extraction. Check the active period and the faction
        controlling the mining system at that time.
        """
        return self._squadron_effect(state, moment, system_faction, "fragments", None)

    def _squadron_effect(
        self,
        state: Mapping[str, str] | None,
        moment: str | datetime | None,
        system_faction: str | None,
        effect: str,
        counted_in_points: bool | None,
    ) -> float:
        period = squadron_at(state, moment)
        if period is None:
            return 0.0
        faction = period.faction or str((state or {}).get("faction") or "")
        total = 0.0
        for slot, key in (("principal", period.principal), ("faction", period.faction_advantage)):
            advantage = self.squadron.get(str(key or ""))
            if advantage is None or advantage.effect != effect or advantage.value <= 0:
                continue
            if counted_in_points is not None and advantage.control_points != counted_in_points:
                continue
            if slot == "faction" and not same_faction(faction, system_faction):
                continue
            total += float(advantage.value)
        return total

    def hq_power(self, system_name: str | None) -> str | None:
        """Puissance dont `system_name` est la capitale, ou None."""
        if not system_name:
            return None
        lowered = system_name.strip().lower()
        for power, hq in self.headquarters.items():
            if hq.strip().lower() == lowered:
                return power
        return None

    # --- outils de minage --------------------------------------------------------------------------------

    def tool_label(
        self,
        signature: str | None,
        lang: str | None = None,
        *,
        short: bool = False,
        name_of: Callable[[str], str] | None = None,
    ) -> str:
        """Signature d'outillage (`miningtoolv2_large+laser_medium`) en clair : le nom de chaque outil dans les termes
        du jeu (`lang` : ceux d'un client, None : ceux de l'affichage ; `short` : la forme courte d'Emerit), sa taille
        dans la langue de l'interface. Une famille que le fichier de règles ne connaît pas garde le terme qu'elle a.
        `name_of` : comment nommer un outil, à la place de `terms.term` (un document le marque, pour que son infobulle
        donne le nom du client)."""
        if prose.is_structured():
            return _structured_tool_label(self, signature, lang, short=short, name_of=name_of)
        if not signature:
            return i18n.tr("outil inconnu")
        parts: list[str] = []
        for family, size in parse_tool_signature(signature):
            name = name_of(family) if name_of is not None else terms.term("mining_tool", family, lang, short=short)
            parts.append(
                f"{name} ({i18n.tr(TOOL_SIZE_LABELS[size]) if size in TOOL_SIZE_LABELS else size})" if size else name
            )
        return " + ".join(parts) or i18n.tr("outil inconnu")

    def tool_methods(self, signature: str | None) -> frozenset[str]:
        """Les méthodes de minage qu'un outillage permet (`[mining.tools.<famille>] method`) : la salve et le laser
        coupent en surface (« laser »), les charges sismiques ouvrent le cœur ; vide sans outil connu."""
        return frozenset(
            tool.method
            for family, _size in parse_tool_signature(signature or "")
            if (tool := self.tools.get(family)) is not None and tool.method
        )

    def tool_conflict(self, signature: str | None) -> str | None:
        """Phrase d'alerte quand l'outillage mêle des outils qui se gênent, ou None."""
        if prose.is_structured():
            return _structured_tool_conflict(self, signature)
        families = [family for family, _size in parse_tool_signature(signature or "")]
        for family in families:
            tool = self.tools.get(family)
            if tool is None:
                continue
            clashes = [other for other in tool.conflicts if other in families]
            if clashes:
                names = [terms.term("mining_tool", other, short=True) for other in clashes]
                own = terms.term("mining_tool", family, short=True)
                return f"{own} combinée à {', '.join(names)} : perte du bonus de fragments"
        return None

    def res_class(self, label: str | None) -> str:
        if not label:
            return ""
        return self.res_levels.get(label.strip(), "")

    # --- astéroïdes ----------------------------------------------------------------------------------------

    @property
    def laser(self) -> dict[str, tuple[str, ...]]:
        """Classes d'anneaux où la marchandise se mine au laser (compatibilité ascendante)."""
        return self.rings_for("laser")

    @property
    def core(self) -> dict[str, tuple[str, ...]]:
        return self.rings_for("core")

    def rings_for(self, method: str) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        for commodity, rings in self.asteroid.items():
            classes = tuple(ring for ring in RING_CLASSES if method in rings.get(ring, ()))
            if classes:
                out[commodity] = classes
        return out

    def confirmed_methods(self, commodity: str, ring_class: str | None) -> tuple[str, ...]:
        """Methods with independent evidence for this mineral and ring."""
        if not ring_class:
            return ()
        uncertain = self.unverified_methods.get(commodity, {}).get(ring_class, ())
        return tuple(m for m in self.asteroid.get(commodity, {}).get(ring_class, ()) if m not in uncertain)

    def methods_of(self, commodity: str) -> tuple[str, ...]:
        """Méthodes qui donnent la marchandise, dans au moins un type d'anneau."""
        rings = self.asteroid.get(commodity, {})
        return tuple(m for m in ASTEROID_METHODS if any(m in ms for ms in rings.values()))

    def entries(self, methods: frozenset[str] | set[str] | tuple[str, ...]) -> dict[str, tuple[tuple[str, ...], str]]:
        """Marchandises d'astéroïdes accessibles avec ces méthodes : symbole -> (classes d'anneaux, méthode de mesure).

        La méthode de mesure est celle qui sert à lire la part dans tes prospections : la première méthode
        choisie dans l'ordre laser, abrasion, sous-surface (proportion des fragments), sinon le cœur (part
        d'astéroïdes à cœur).
        """
        selected = {m for m in methods if m in ASTEROID_METHODS}
        out: dict[str, tuple[tuple[str, ...], str]] = {}
        if not selected:
            return out
        for commodity, rings in self.asteroid.items():
            classes = tuple(ring for ring in RING_CLASSES if selected & set(rings.get(ring, ())))
            if not classes:
                continue
            available = {m for ring in classes for m in rings[ring] if m in selected}
            measure = next((m for m in ASTEROID_METHODS if m in available), "laser")
            out[commodity] = (classes, measure)
        return out

    def compatible(
        self, commodity: str, ring_class: str | None, methods: frozenset[str] | tuple[str, ...] = ("laser",)
    ) -> bool | None:
        """True/False si la marchandise est connue pour ces méthodes ; None si elle est inconnue."""
        entry = self.entries(methods).get(commodity)
        if entry is None or ring_class is None:
            return None
        return ring_class in entry[0]

    def frequency_of(self, commodity: str, ring_class: str | None, method: str | None = "laser") -> float | None:
        """Share of laser prospect readings with this mineral on rings without its documented hotspot."""
        if ring_class is None or method != "laser":
            return None
        if "laser" not in self.confirmed_methods(commodity, ring_class):
            return self.frequency.get(commodity, {}).get(ring_class)
        measured = self.measured_priors.rate(commodity, ring_class, self.verification.prior_min_asteroids)
        if measured is not None:
            return measured
        explicit = self.frequency.get(commodity, {}).get(ring_class)
        if explicit is not None:
            return explicit
        short = self.measured_priors.rate(commodity, ring_class, self.verification.prospect_min_asteroids)
        # No hits in a short series does not establish that this known resource is unavailable.
        return short if short else None

    def hotspot_prior(self, ring_class: str | None, commodity: str | None = None) -> float | None:
        """Prefer readings from rings with this hotspot. Otherwise use the mineral's ordinary laser presence."""
        if ring_class is None:
            return None
        if commodity:
            if "laser" not in self.confirmed_methods(commodity, ring_class):
                return None
            measured = self.measured_priors.rate(
                commodity, ring_class, self.verification.prior_min_asteroids, hotspot=True
            )
            if measured is not None:
                return measured
            short = self.measured_priors.rate(
                commodity, ring_class, self.verification.prospect_min_asteroids, hotspot=True
            )
            if short:
                return short
            ordinary = self.frequency_of(commodity, ring_class)
            if ordinary is not None:
                return ordinary
        # Compatibility with explicitly supplied reference tables.
        explicit = [table[ring_class] for table in self.frequency.values() if ring_class in table]
        return max(explicit, default=None)

    # --- planétaire ----------------------------------------------------------------------------------------

    def planetary_compatible(self, commodity: str, body_class: str | None) -> bool | None:
        classes = self.planetary.get(commodity)
        if classes is None or body_class is None:
            return None
        return body_class in classes


def _rare_trade_rule(section: Any) -> RareTradeRule | None:
    if section is None:
        return None
    if (
        not isinstance(section, dict)
        or section.get("basis") != "profit_or_proceeds"
        or section.get("confidence") != "C"
    ):
        raise ValueError("[score.rare_trade] requires the explicit two-basis confidence C model")
    unit = section.get("credits_per_merit")
    try:
        valid_unit = type(unit) in (int, float) and math.isfinite(unit) and unit > 0
    except OverflowError:
        valid_unit = False
    if not valid_unit:
        raise ValueError("[score.rare_trade] credits_per_merit must be finite and positive")
    source = section.get("source")
    if not isinstance(source, str) or not source.startswith("https://"):
        raise ValueError("[score.rare_trade] requires its public source")
    for key in ("source_date", "reviewed_at"):
        value = section.get(key)
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError("[score.rare_trade] requires ISO dates")
    return RareTradeRule(float(unit), source, section["source_date"], section["reviewed_at"])


def _score(section: Any) -> ScoreRules:
    if not isinstance(section, dict):
        return ScoreRules()
    formula = str(section.get("merits_formula", "sqrt"))
    if formula not in ("sqrt", "linear"):
        raise ValueError(f"[score] merits_formula inconnue : {formula!r} (attendu sqrt ou linear)")
    rates = section.get("tons_per_hour")
    tons = (
        {str(k): float(v) for k, v in rates.items() if isinstance(v, int | float) and not isinstance(v, bool)}
        if isinstance(rates, dict)
        else {}
    )
    coefficient = section.get("merits_coefficient")
    measured_at: str | None = None
    raw_levels = section.get("merits_coefficient_penalties")
    if isinstance(raw_levels, str) and ":" in raw_levels:
        ssp, bfp = (normalize_penalty(part) for part in raw_levels.split(":", 1))
        if ssp is None or bfp is None:
            raise ValueError(f"[score] merits_coefficient_penalties illisible : {raw_levels!r} (attendu ssp:bfp)")
        measured_at = f"{ssp}:{bfp}"
    lot = section.get("sale_lot_tons")
    penalties_raw = section.get("penalties") if isinstance(section.get("penalties"), dict) else {}
    unknown: str | None = None
    raw_unknown = penalties_raw.get("unknown")
    if isinstance(raw_unknown, str) and raw_unknown.strip():
        levels = [normalize_penalty(part) for part in raw_unknown.split(":", 1)]
        if len(levels) != 2 or None in levels:
            raise ValueError(f"[score.penalties] unknown illisible : {raw_unknown!r} (attendu ssp:bfp)")
        unknown = f"{levels[0]}:{levels[1]}"
    penalties: dict[str, dict[str, float]] = {}
    for kind, levels in penalties_raw.items():
        if not isinstance(levels, dict):
            continue
        penalties[str(kind)] = {
            level: float(factor)
            for raw_level, factor in levels.items()
            if (level := normalize_penalty(raw_level)) and isinstance(factor, int | float)
        }
    # la loi mesurée de l'acquisition (`[score.acquisition]`, 2 octobre 2026) : un coefficient positif, son intervalle,
    # sa date
    acquisition = section.get("acquisition") if isinstance(section.get("acquisition"), dict) else {}
    raw_acquisition = acquisition.get("coefficient")
    acquisition_coefficient: float | None = None
    if isinstance(raw_acquisition, int | float) and not isinstance(raw_acquisition, bool):
        if float(raw_acquisition) <= 0:
            raise ValueError(f"[score.acquisition] coefficient doit être positif : {raw_acquisition!r}")
        acquisition_coefficient = float(raw_acquisition)
    raw_interval = acquisition.get("interval")
    interval: tuple[float, float] | None = None
    if isinstance(raw_interval, list) and len(raw_interval) == 2:
        low, high = (float(value) for value in raw_interval)
        if not low <= (acquisition_coefficient or low) <= high:
            raise ValueError(f"[score.acquisition] coefficient hors de son intervalle : {raw_interval!r}")
        interval = (low, high)
    return ScoreRules(
        merits_formula=formula,
        merits_coefficient=float(coefficient) if isinstance(coefficient, int | float) else None,
        merits_coefficient_penalties=measured_at,
        merits_rounding=int(section.get("merits_rounding", 4)),
        sale_lot_tons=float(lot) if isinstance(lot, int | float) and lot > 0 else None,
        tons_per_hour=tons,
        min_session_seconds=int(section.get("min_session_seconds", 600)),
        min_samples=int(section.get("min_samples", 3)),
        basket_sessions=max(1, int(section.get("basket_sessions", 3))),
        plain_rate_share=(
            float(section["plain_rate_share"])
            if isinstance(section.get("plain_rate_share"), int | float)
            and not isinstance(section.get("plain_rate_share"), bool)
            and 0 < float(section["plain_rate_share"]) <= 1
            else None
        ),
        plain_presence=(
            float(section["plain_presence"])
            if isinstance(section.get("plain_presence"), int | float)
            and not isinstance(section.get("plain_presence"), bool)
            and 0 < float(section["plain_presence"]) <= 1
            else None
        ),
        source=str(section.get("source", "")),
        penalties=penalties,
        penalties_source=str(penalties_raw.get("source", "")) if penalties_raw else "",
        penalties_unknown=unknown,
        penalties_effects=(
            tuple(str(effect) for effect in penalties_raw["effects"])
            if isinstance(penalties_raw.get("effects"), list)
            else ("undermining",)
        ),
        acquisition_coefficient=acquisition_coefficient,
        acquisition_interval=interval,
        acquisition_measured_at=str(acquisition.get("measured_at") or ""),
        acquisition_source=str(acquisition.get("source") or ""),
        acquisition_estimate_margin=max(0.0, float(acquisition.get("estimate_margin") or 0.0)),
        rare_trade=_rare_trade_rule(section.get("rare_trade")),
    )


def _mining_rules(section: Any) -> MiningRules:
    if not isinstance(section, dict):
        return MiningRules()
    ranges_raw = section.get("acquisition_range_ly") if isinstance(section.get("acquisition_range_ly"), dict) else {}
    ranges = {
        str(state): float(value)
        for state, value in ranges_raw.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }
    states = section.get("acquisition_source_states")
    return MiningRules(
        undermining_same_system=bool(section.get("undermining_same_system", True)),
        carrier_transfer_keeps_merits=bool(section.get("carrier_transfer_keeps_merits", False)),
        station_refined_keeps_merits=bool(section.get("station_refined_keeps_merits", False)),
        full_hold_refined_keeps_merits=bool(section.get("full_hold_refined_keeps_merits", False)),
        reinforcement_same_system=bool(section.get("reinforcement_same_system", True)),
        acquisition_source_states=(
            tuple(str(s) for s in states) if isinstance(states, list) else ("Fortified", "Stronghold")
        ),
        acquisition_range_ly=ranges or {"Fortified": 20.0, "Stronghold": 30.0},
        sale_checks_source=value.strip() if isinstance(value := section.get("sale_checks_source"), str) else "",
    )


def _drones(section: Any) -> DroneRules:
    if not isinstance(section, dict):
        return DroneRules()
    defaults = DroneRules()
    yields_raw = section.get("synthesis_yield") if isinstance(section.get("synthesis_yield"), dict) else {}
    yields = {str(k): int(v) for k, v in yields_raw.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0}
    materials_raw = section.get("synthesis_materials") if isinstance(section.get("synthesis_materials"), dict) else {}
    materials = {
        str(k): int(v) for k, v in materials_raw.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0
    }
    services = section.get("rearm_services")
    return DroneRules(
        drone_tons=int(_number(section.get("drone_tons"), float(defaults.drone_tons))),
        synthesis_yield=yields or dict(defaults.synthesis_yield),
        synthesis_recipe=str(section.get("synthesis_recipe") or defaults.synthesis_recipe),
        synthesis_materials=materials or dict(defaults.synthesis_materials),
        rearm_services=(
            tuple(str(item).strip().lower() for item in services)
            if isinstance(services, list)
            else defaults.rearm_services
        ),
        reconnect_flight_seconds=_number(section.get("reconnect_flight_seconds"), defaults.reconnect_flight_seconds),
        source=str(section.get("source") or ""),
    )


def _mixed_hold(section: Any) -> MixedHoldRules:
    if not isinstance(section, dict):
        return MixedHoldRules()
    defaults = MixedHoldRules()
    raw = section.get("classes") if isinstance(section.get("classes"), dict) else {}
    classes = {
        str(name): MixedHoldClass(
            tons_per_point=_number(entry.get("tons_per_point"), 0.0),
            time_scale=_number(entry.get("time_scale"), 1.0),
        )
        for name, entry in raw.items()
        if isinstance(entry, dict) and _number(entry.get("tons_per_point"), 0.0) > 0
    }
    return MixedHoldRules(
        prospect_seconds=_number(section.get("prospect_seconds"), defaults.prospect_seconds),
        kept_seconds=_number(section.get("kept_seconds"), defaults.kept_seconds),
        ton_seconds=_number(section.get("ton_seconds"), defaults.ton_seconds),
        min_asteroids=int(_number(section.get("min_asteroids"), float(defaults.min_asteroids))),
        min_gain=_number(section.get("min_gain"), defaults.min_gain),
        classes=classes,
        source=str(section.get("source") or ""),
    )


def _rhino(section: Any) -> RhinoRules:
    if not isinstance(section, dict):
        return RhinoRules()
    defaults = RhinoRules()
    raw = section.get("vehicles") if isinstance(section.get("vehicles"), dict) else {}
    vehicles = {
        str(k).strip().lower(): int(v)
        for k, v in raw.items()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    max_rigs = max(1, int(_number(section.get("max_rigs"), defaults.max_rigs)))
    low = max(1, min(max_rigs, int(_number(section.get("placement_low_rigs"), defaults.placement_low_rigs))))
    high = max(low, min(max_rigs, int(_number(section.get("placement_high_rigs"), defaults.placement_high_rigs))))
    return RhinoRules(
        vehicles=vehicles or dict(defaults.vehicles),
        max_rigs=max_rigs,
        placement_low_rigs=low,
        placement_rank_rigs=max(
            low, min(high, _number(section.get("placement_rank_rigs"), defaults.placement_rank_rigs))
        ),
        placement_high_rigs=high,
        rig_chunks=int(_number(section.get("rig_chunks"), float(defaults.rig_chunks))),
        rig_cycle_minutes=_number(section.get("rig_cycle_minutes"), defaults.rig_cycle_minutes),
        collection_gap_seconds=_number(section.get("collection_gap_seconds"), defaults.collection_gap_seconds),
        full_collection_tons=int(_number(section.get("full_collection_tons"), float(defaults.full_collection_tons))),
        min_collections=max(2, int(_number(section.get("min_collections"), float(defaults.min_collections)))),
        dock_fits_ship_hold=bool(section.get("dock_fits_ship_hold", defaults.dock_fits_ship_hold)),
        rig_range_m=max(1.0, _number(section.get("rig_range_m"), defaults.rig_range_m)),
        rig_warn_m=max(0.0, _number(section.get("rig_warn_m"), defaults.rig_warn_m)),
        rig_alert_m=max(0.0, _number(section.get("rig_alert_m"), defaults.rig_alert_m)),
        deposit_radius_m=max(1.0, _number(section.get("deposit_radius_m"), defaults.deposit_radius_m)),
        sortie_target_minutes=max(0.0, _number(section.get("sortie_target_minutes"), defaults.sortie_target_minutes)),
        source=str(section.get("source") or ""),
    )


def _mining_tool(section: Any) -> MiningTool:
    if not isinstance(section, dict):
        return MiningTool()
    rate = section.get("fragments_per_minute")
    conflicts = section.get("conflicts")
    return MiningTool(
        bonus_tons=float(section.get("bonus_tons", 0.0) or 0.0),
        fragments_per_minute=float(rate) if isinstance(rate, int | float) and not isinstance(rate, bool) else None,
        compatible_ships=tuple(section.get("compatible_ships", ())),
        conflicts=tuple(str(c) for c in conflicts) if isinstance(conflicts, list) else (),
        method=str(section.get("method", "")) if section.get("method") in ASTEROID_METHODS else "",
    )


def _verification(section: Any) -> VerificationRules:
    if not isinstance(section, dict):
        return VerificationRules()
    values: dict[str, Any] = {}
    for item in fields(VerificationRules):
        raw = section.get(item.name)
        if raw is None:
            continue
        if item.name == "merit_ceilings":
            if isinstance(raw, dict):
                values[item.name] = {
                    str(key): float(value)
                    for key, value in raw.items()
                    if isinstance(value, int | float) and not isinstance(value, bool) and value > 0
                }
            continue
        if item.type in ("bool", bool):
            values[item.name] = bool(raw)
        elif item.type in ("float", float):
            values[item.name] = float(raw)
        else:
            values[item.name] = int(raw)
    return VerificationRules(**values)


def _asteroid_table(
    section: Any,
) -> tuple[dict[str, dict[str, tuple[str, ...]]], dict[str, dict[str, float]], set[str], dict[str, int]]:
    """Lit une section `commodities` (fichier généré ou surcharge) : anneaux, fréquences, hotspots, prix."""
    rings: dict[str, dict[str, tuple[str, ...]]] = {}
    frequency: dict[str, dict[str, float]] = {}
    hotspots: set[str] = set()
    prices: dict[str, int] = {}
    if not isinstance(section, dict):
        return rings, frequency, hotspots, prices
    for commodity, spec in section.items():
        if not isinstance(spec, dict):
            continue
        symbol = str(commodity)
        per_ring: dict[str, tuple[str, ...]] = {}
        for ring in RING_CLASSES:
            methods = spec.get(ring)
            if isinstance(methods, list):
                chosen = tuple(
                    dict.fromkeys(
                        METHOD_ALIASES[str(m).lower()]
                        for m in methods
                        if str(m).lower() in METHOD_ALIASES and METHOD_ALIASES[str(m).lower()] in ASTEROID_METHODS
                    )
                )
                if chosen:
                    per_ring[ring] = chosen
        if per_ring or symbol in rings:
            rings[symbol] = per_ring
        freq = spec.get("frequency")
        if isinstance(freq, dict):
            frequency[symbol] = {
                ring: float(value)
                for ring, value in freq.items()
                if ring in RING_CLASSES and isinstance(value, int | float)
            }
        if spec.get("hotspot") is True:
            hotspots.add(symbol)
        price = spec.get("gal_avg")
        if isinstance(price, int | float) and not isinstance(price, bool):
            prices[symbol] = int(price)
    return rings, frequency, hotspots, prices


def _wiki_methods(commodities, mining, rings):
    """Keep a possible deposit on the map and qualify each tool from independent evidence."""
    corroborated = mining.get("method_evidence", {})
    disputed = mining.get("disputed_methods", {})
    unverified = {}
    for symbol, spec in commodities.items():
        if not isinstance(spec, dict):
            continue
        for ring in RING_CLASSES:
            possible = set()
            if ring in spec.get("surface_or_subsurface_rings", ()):
                possible.update(("laser", "abrasion", "subsurface"))
            if ring in spec.get("core_rings", ()):
                possible.add("core")
            if not possible:
                continue
            supported = corroborated.get(ring, {})
            uncertain = tuple(
                m
                for m in ASTEROID_METHODS
                if m in possible
                and (symbol in disputed.get(ring, {}).get(m, ()) or m != "core" and symbol not in supported.get(m, ()))
            )
            rings.setdefault(symbol, {})[ring] = tuple(m for m in ASTEROID_METHODS if m in possible)
            if uncertain:
                unverified.setdefault(symbol, {})[ring] = uncertain
    return unverified


def _planetary_table(section: Any) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    if not isinstance(section, dict):
        return out
    for commodity, spec in section.items():
        bodies = spec.get("bodies") if isinstance(spec, dict) else spec
        if isinstance(bodies, list):
            classes = tuple(dict.fromkeys(b for b in (normalize_body_class(str(x)) for x in bodies) if b))
            if classes:
                out[str(commodity)] = classes
    return out


def _prospecting(rows: Any) -> tuple[ProspectingSurvey, ...]:
    if rows is None:
        return ()
    if not isinstance(rows, list):
        raise ValueError("Invalid mining.prospecting surveys")
    surveys = []
    for row in rows:
        try:
            survey = ProspectingSurvey(**row)
        except TypeError as error:
            raise ValueError("Invalid mining.prospecting survey") from error
        if (
            not all(isinstance(s, str) and s for s in (survey.commodity, survey.body_class, survey.volcanism))
            or any(
                type(n) is not int or n < 1 for k, n in row.items() if k not in {"commodity", "body_class", "volcanism"}
            )
            or survey.bodies > survey.locations
            or survey.nonvolcanic_bodies > survey.nonvolcanic_locations
        ):
            raise ValueError("Invalid mining.prospecting sample")
        surveys.append(survey)
    return tuple(surveys)


def _number(value: Any, default: float) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else default


def _combined_bids(groups: Any, ratios: dict[str, dict[str, float]]) -> dict:
    result = {}
    for keys, entries in groups.items() if isinstance(groups, dict) else ():
        states = tuple(sorted(set(bgs_states(str(keys).split(",")))))
        if len(states) < 2 or not isinstance(entries, dict):
            continue
        for ore, entry in entries.items():
            if not isinstance(entry, dict) or not set(states).issubset(ratios.get(ore, {})):
                continue
            mean, median_bid, upper = (_number(entry.get(k), 0) for k in ("mean", "median", "p90"))
            systems = entry.get("systems")
            if type(systems) is int and systems > 0 and 1 <= mean < math.inf and 1 <= median_bid <= upper < math.inf:
                result.setdefault(",".join(states), {})[ore] = median_bid / mean, upper / mean
    return result


def _state_prices(section: Any, table: dict[str, Any] | None) -> StatePrices:
    """Seuils de `[market]` et table mesurée des prix par état (`data/state_prices.toml`)."""
    section = section if isinstance(section, dict) else {}
    table = table or {}
    ratios: dict[str, dict[str, float]] = {}
    upper_ratios: dict[str, dict[str, float]] = {}
    raw = table.get("ratios") if isinstance(table.get("ratios"), dict) else {}
    for commodity, states in raw.items():
        if not isinstance(states, dict):
            continue
        medians = {}
        upper = {}
        for state, entry in states.items():
            if not isinstance(entry, dict):
                continue
            median = _number(entry.get("median"), 0)
            if not math.isfinite(median) or median <= 0:
                continue
            medians[str(state)] = median
            p90 = _number(entry.get("p90"), 0)
            if math.isfinite(p90) and p90 >= median:
                upper[str(state)] = p90
        if medians:
            ratios[str(commodity)] = medians
            upper_ratios[str(commodity)] = upper
    means_raw = table.get("means") if isinstance(table.get("means"), dict) else {}
    notes = section.get("sale_notes")
    defaults = StatePrices()
    return StatePrices(
        ratios=ratios,
        upper_ratios=upper_ratios,
        combined_bids=_combined_bids(section.get("combined_bids"), ratios),
        means={str(k): int(v) for k, v in means_raw.items() if isinstance(v, int | float) and not isinstance(v, bool)},
        measured=str(table.get("measured", "")),
        observations=int(_number(table.get("observations"), 0)),
        margin=_number(section.get("state_price_margin"), defaults.margin),
        collapse=_number(section.get("state_collapse"), defaults.collapse),
        boost=_number(section.get("state_boost"), defaults.boost),
        min_age_hours=_number(section.get("state_price_min_age_hours"), defaults.min_age_hours),
        demand_refill_minutes=_number(section.get("demand_refill_minutes"), defaults.demand_refill_minutes),
        demand_limits_sale=bool(section.get("demand_limits_sale", defaults.demand_limits_sale)),
        sibling_min_bracket=int(_number(section.get("sibling_min_bracket"), float(defaults.sibling_min_bracket))),
        sale_notes={key: value for key, value in notes.items() if isinstance(value, str) and value.strip()}
        if isinstance(notes, dict)
        else {},
    )


def _measured_priors(table: dict[str, Any] | None) -> MeasuredPriors:
    """Table mesurée des a priori de minage (`data/measured_priors.toml`)."""
    table = table or {}

    def rates(section: Any) -> dict[str, dict[str, tuple[int, float]]]:
        out: dict[str, dict[str, tuple[int, float]]] = {}
        if not isinstance(section, dict):
            return out
        for commodity, per_class in section.items():
            if not isinstance(per_class, dict):
                continue
            found: dict[str, tuple[int, float]] = {}
            for klass, entry in per_class.items():
                if klass not in RING_CLASSES or not isinstance(entry, dict):
                    continue
                n, rate = entry.get("n"), entry.get("rate")
                if isinstance(n, int) and not isinstance(n, bool) and isinstance(rate, int | float):
                    found[str(klass)] = (n, float(rate))
            if found:
                out[str(commodity)] = found
        return out

    hotspots: dict[str, dict[str, int]] = {}
    section = table.get("hotspots")
    if isinstance(section, dict):
        for commodity, counts in section.items():
            if isinstance(counts, dict):
                found = {
                    str(k): int(v)
                    for k, v in counts.items()
                    if k in RING_CLASSES and isinstance(v, int) and not isinstance(v, bool)
                }
                if found:
                    hotspots[str(commodity)] = found
    return MeasuredPriors(
        frequency=rates(table.get("frequency")),
        hotspot_frequency=rates(table.get("hotspot_frequency")),
        hotspots=hotspots,
        measured=str(table.get("measured", "")),
        asteroids=int(_number(table.get("asteroids"), 0)),
    )


def _hotspot_rings(table: dict[str, Any] | None) -> HotspotRings:
    """Table mesurée des classes d'anneaux qui portent les hotspots (`data/hotspot_rings.toml`)."""
    table = table or {}

    def counts(section: Any) -> dict[str, dict[str, int]]:
        if not isinstance(section, dict):
            return {}
        out: dict[str, dict[str, int]] = {}
        for commodity, values in section.items():
            if isinstance(values, dict):
                found = {
                    str(k): int(v)
                    for k, v in values.items()
                    if k in RING_CLASSES and isinstance(v, int) and not isinstance(v, bool)
                }
                if found:
                    out[str(commodity)] = found
        return out

    defaults = HotspotRings()
    return HotspotRings(
        mixed=counts(table.get("mixed")),
        anywhere=counts(table.get("anywhere")),
        measured=str(table.get("measured", "")),
        rings=int(_number(table.get("rings"), 0)),
        min_samples=int(_number(table.get("min_samples"), defaults.min_samples)),
    )


def _activities(section: Any) -> dict[str, Activity]:
    """Catalogue des activités de `[powerplay.activities]`, dans l'ordre du fichier."""
    entries = (section or {}).get("activities") if isinstance(section, dict) else None
    out: dict[str, Activity] = {}
    if not isinstance(entries, dict):
        return out
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        out[str(key)] = Activity(
            key=str(key),
            detail=str(entry.get("detail", "")),
            note=str(entry.get("note", "")),
            targets=_names(entry.get("targets")),
            needs=_names(entry.get("needs")),
            unit=str(entry.get("unit", "")),
            rate=_number(entry.get("rate"), 0.0),
            rate_source=str(entry.get("rate_source", "")),
            effect_rates=tuple(
                (str(effect), float(value))
                for effect, value in (entry.get("rates") or {}).items()
                if isinstance(value, int | float) and not isinstance(value, bool) and value > 0
            )
            if isinstance(entry.get("rates"), dict)
            else (),
            passive=str(entry.get("passive", "")),
            odyssey=bool(entry.get("odyssey", False)),
            legality=str(entry.get("legality", "")),
            undermining_against=_names(entry.get("undermining_against")),
            stronghold_carrier="works" if str(entry.get("stronghold_carrier", "")) == "works" else "blocks",
            followed_faction=_conduct(entry.get("followed_faction"), str(key)),
            followed_faction_owner="port" if str(entry.get("followed_faction_owner", "")) == "port" else "system",
            followed_faction_reason=str(entry.get("followed_faction_reason", "")),
            followed_faction_source=str(entry.get("followed_faction_source", "")),
            acquisition_conflict_only=bool(entry.get("acquisition_conflict_only", False)),
            handin_counter="none" if str(entry.get("handin_counter", "")) == "none" else "system",
            handin_counter_source=str(entry.get("handin_counter_source", "")),
        )
    return out


def _loops(section: Any) -> LoopRules:
    """Section `[powerplay.loops]` et ses sous-sections `transport`, `transport.quota` et `flood`."""
    if not isinstance(section, dict):
        return LoopRules()
    base = LoopRules()

    def table(parent: Any, name: str) -> dict[str, Any]:
        value = parent.get(name) if isinstance(parent, dict) else None
        return value if isinstance(value, dict) else {}

    transport, flood = table(section, "transport"), table(section, "flood")
    quota = table(transport, "quota")
    origins_raw = table(transport, "origins")
    origins = {str(effect): _names(states) for effect, states in origins_raw.items()} if origins_raw else base.origins
    tiers_raw = table(quota, "tiers")
    tiers = base.quota_tiers
    if tiers_raw:
        parsed: list[tuple[int, int]] = []
        for rank, units in tiers_raw.items():
            if not str(rank).isdigit() or not isinstance(units, int) or isinstance(units, bool) or units <= 0:
                raise ValueError(f"[powerplay.loops.transport.quota.tiers] palier invalide : {rank!r} = {units!r}")
            parsed.append((int(rank), int(units)))
        tiers = tuple(sorted(parsed))
    return LoopRules(
        loop_max_minutes=_positive(section.get("loop_max_minutes"), base.loop_max_minutes, "loop_max_minutes"),
        unit_merits=_positive(transport.get("unit_merits"), base.unit_merits, "unit_merits"),
        unit_source=str(transport.get("unit_source", "")),
        rounding_merits=_positive(transport.get("rounding_merits"), base.rounding_merits, "rounding_merits"),
        origins=origins,
        from_headquarters=bool(transport.get("from_headquarters", base.from_headquarters)),
        quota_window_minutes=_positive(quota.get("window_minutes"), base.quota_window_minutes, "window_minutes"),
        quota_step_units=int(_positive(quota.get("step_units"), base.quota_step_units, "step_units")),
        quota_step_ranks=int(_positive(quota.get("step_ranks"), base.quota_step_ranks, "step_ranks")),
        quota_tiers=tiers,
        quota_source=str(quota.get("source", "")),
        flood_law_power=str(canonical_power(flood.get("law_power")) or flood.get("law_power") or base.flood_law_power),
        flood_law_effect=str(flood.get("law_effect", base.flood_law_effect)),
        flood_origin_candidates=int(
            _positive(flood.get("origin_candidates"), base.flood_origin_candidates, "origin_candidates")
        ),
    )


FOLLOWED_CONDUCTS = ("avoid", "warn")


def _conduct(value: Any, key: str) -> str:
    """La conduite d'une activité chez la faction suivie : « avoid », « warn », ou vide ; toute autre valeur est une
    faute de frappe du fichier de règles, qui ne doit pas passer pour « rien »."""
    if value is None or value == "":
        return ""
    if value not in FOLLOWED_CONDUCTS:
        raise ValueError(f"powerplay.activities.{key}.followed_faction invalide : {value!r}")
    return str(value)


def _power_kills(section: Any) -> PowerKillRules:
    """Loi des agents de puissance abattus, section `[powerplay.power_kills]`."""
    if not isinstance(section, dict):
        return PowerKillRules()
    raw = section.get("rank_weights") if isinstance(section.get("rank_weights"), dict) else {}
    return PowerKillRules(
        rank_weights={
            str(rank): int(value)
            for rank, value in raw.items()
            if isinstance(value, int) and not isinstance(value, bool) and value > 0
        },
        measured_ranks=_names(section.get("measured_ranks")),
        crime_share=_number(section.get("crime_share"), 0.0),
        legacy_crime_until=str(
            section.get("legacy_crime_until")
            or _read_packaged("game_rules.toml")["powerplay"]["power_kills"]["legacy_crime_until"]
        ),
        source=str(section.get("source", "")),
    )


def _positive(value: Any, default: float, name: str) -> float:
    """Nombre strictement positif d'une section de règles, ou la valeur par défaut s'il manque."""
    if value is None:
        return default
    if not isinstance(value, int | float) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} invalide : {value!r}")
    return float(value)


def _weights(value: Any, default: dict[str, float], name: str) -> dict[str, float]:
    if not isinstance(value, dict):
        return dict(default)
    return {str(key): _positive(item, 1.0, f"{name}.{key}") for key, item in value.items()}


def _bounds(value: Any, default: tuple[float, float], name: str) -> tuple[float, float]:
    """Intervalle [bas, haut] d'une section de règles (deux nombres, bas < haut), sinon la valeur par défaut."""
    if value is None:
        return default
    numbers = (
        [item for item in value if isinstance(item, int | float) and not isinstance(item, bool)]
        if isinstance(value, list)
        else []
    )
    if len(numbers) != 2 or len(value) != 2 or numbers[0] >= numbers[1]:
        raise ValueError(f"{name} invalide : {value!r}")
    return float(numbers[0]), float(numbers[1])


def _control(section: Any) -> ControlRules:
    """Section `[powerplay.control]` : bandes et seuils du contrôle d'un système."""
    if not isinstance(section, dict):
        return ControlRules()
    base = ControlRules()
    return ControlRules(
        bands=_weights(section.get("bands"), base.bands, "[powerplay.control] bands"),
        conflict_threshold=_positive(section.get("conflict_threshold"), base.conflict_threshold, "conflict_threshold"),
        conflict_min_powers=int(
            _positive(section.get("conflict_min_powers"), float(base.conflict_min_powers), "conflict_min_powers")
        ),
        acquisition_threshold=_positive(
            section.get("acquisition_threshold"), base.acquisition_threshold, "acquisition_threshold"
        ),
        carry_over_cap=_positive(section.get("carry_over_cap"), base.carry_over_cap, "carry_over_cap"),
        decay_floor=_positive(section.get("decay_floor"), base.decay_floor, "decay_floor"),
        emergency_defence=_positive(section.get("emergency_defence"), base.emergency_defence, "emergency_defence"),
        outlier_progress=_positive(section.get("outlier_progress"), base.outlier_progress, "outlier_progress"),
        wrap_divisors=_weights(section.get("wrap_divisors"), base.wrap_divisors, "[powerplay.control] wrap_divisors"),
        wrapped_bounds=_bounds(section.get("wrapped_bounds"), base.wrapped_bounds, "wrapped_bounds"),
        wrap_source=str(section.get("wrap_source", "")),
        lowest_written=_weights(
            section.get("lowest_written"), base.lowest_written, "[powerplay.control] lowest_written"
        ),
        clamp_tolerance=_positive(section.get("clamp_tolerance"), base.clamp_tolerance, "clamp_tolerance"),
        share_tolerance_cp=_positive(section.get("share_tolerance_cp"), base.share_tolerance_cp, "share_tolerance_cp"),
        share_tolerance=_positive(section.get("share_tolerance"), base.share_tolerance, "share_tolerance"),
        sample_gap_minutes=_positive(section.get("sample_gap_minutes"), base.sample_gap_minutes, "sample_gap_minutes"),
        counter_lag_minutes=_positive(
            section.get("counter_lag_minutes"), base.counter_lag_minutes, "counter_lag_minutes"
        ),
        counter_lag_source=str(section.get("counter_lag_source", "")),
        tick_erosion=_weights(section.get("tick_erosion"), base.tick_erosion, "[powerplay.control] tick_erosion"),
        tick_erosion_source=str(section.get("tick_erosion_source", "")),
        source=str(section.get("source", "")),
    )


def _focus(section: Any) -> FocusRules:
    """Section `[powerplay.focus]` : l'heure du changement de la cible du jour (0 à 24, minuit UTC par défaut) et les
    seuils du ciblage déduit des compteurs."""
    if not isinstance(section, dict):
        return FocusRules()
    base = FocusRules()
    hour = section.get("change_hour_utc", base.change_hour_utc)
    if not isinstance(hour, int | float) or isinstance(hour, bool) or not 0 <= hour < 24:
        raise ValueError(f"[powerplay.focus] change_hour_utc invalide : {hour!r}")
    counts = {}
    for name in ("merge_windows", "strong_windows"):
        value = section.get(name, getattr(base, name))
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"[powerplay.focus] {name} invalide : {value!r}")
        counts[name] = value
    return FocusRules(
        change_hour_utc=float(hour),
        change_hour_confirmed=bool(section.get("change_hour_confirmed", base.change_hour_confirmed)),
        exact_points=_positive(section.get("exact_points"), base.exact_points, "[powerplay.focus] exact_points"),
        exact_share=_positive(section.get("exact_share"), base.exact_share, "[powerplay.focus] exact_share"),
        lean_share=_positive(section.get("lean_share"), base.lean_share, "[powerplay.focus] lean_share"),
        source=str(section.get("source", "")),
        **counts,
    )


def _strategy(section: Any) -> StrategyRules:
    """Section `[strategy]` et sa sous-section `[strategy.bgs]` : seuils de l'onglet Stratégie."""
    if not isinstance(section, dict):
        return StrategyRules()
    base = StrategyRules()
    raw_bgs = section.get("bgs") if isinstance(section.get("bgs"), dict) else {}
    bgs_base = BgsStrategyRules()

    def governments(values: Any) -> tuple[str, ...]:
        keys = _bgs_strings(values, "[strategy.bgs] governments")
        if not set(keys).issubset(terms.keys("government")):
            raise ValueError("[strategy.bgs] expected government keys from the game catalogue")
        return keys

    groups = raw_bgs.get("election_groups", [])
    if not isinstance(groups, list):
        raise ValueError("[strategy.bgs] election_groups must be a list of groups")
    election_groups = tuple(governments(group) for group in groups)
    combat_only = governments(raw_bgs.get("combat_only", []))
    if any(set(combat_only).intersection(group) for group in election_groups):
        raise ValueError("[strategy.bgs] combat_only cannot belong to an election group")
    bgs = BgsStrategyRules(
        election_groups=election_groups,
        combat_only=combat_only,
        **{
            name: _positive(raw_bgs.get(name), float(getattr(bgs_base, name)), f"[strategy.bgs] {name}")
            for name in (
                "margin_alert",
                "margin_watch",
                "margin_target",
                "conflict_floor",
                "retreat_threshold",
                "retreat_warning",
                "expansion_threshold",
                "expansion_watch",
                "coup_threshold",
                "drop_alert",
                "takeover_gap",
                "approach_min_closing",
                "approach_min_hours",
            )
        },
        history_days=int(_positive(raw_bgs.get("history_days"), bgs_base.history_days, "[strategy.bgs] history_days")),
        tick_history_days=int(
            _positive(raw_bgs.get("tick_history_days"), bgs_base.tick_history_days, "[strategy.bgs] tick_history_days")
        ),
    )
    windows = section.get("windows_hours")
    hours = (
        tuple(int(_positive(h, 24, "[strategy] windows_hours")) for h in windows)
        if isinstance(windows, list) and windows
        else base.windows_hours
    )
    default_window = int(_positive(section.get("default_window_hours"), base.default_window_hours, "window"))
    if default_window not in hours:
        raise ValueError(f"[strategy] default_window_hours absent de windows_hours : {default_window}")
    return StrategyRules(
        windows_hours=hours,
        default_window_hours=default_window,
        stale_hours=_positive(section.get("stale_hours"), base.stale_hours, "stale_hours"),
        attack_min_cp=_positive(section.get("attack_min_cp"), base.attack_min_cp, "attack_min_cp"),
        fragile_progress=_positive(section.get("fragile_progress"), base.fragile_progress, "fragile_progress"),
        projection_horizon_hours=_positive(
            section.get("projection_horizon_hours"), base.projection_horizon_hours, "projection_horizon_hours"
        ),
        deficit_share=_positive(section.get("deficit_share"), base.deficit_share, "deficit_share"),
        effort_scale_cp=_positive(section.get("effort_scale_cp"), base.effort_scale_cp, "effort_scale_cp"),
        attack_now_max_cp=_positive(section.get("attack_now_max_cp"), base.attack_now_max_cp, "attack_now_max_cp"),
        fresh_days=_positive(section.get("fresh_days"), base.fresh_days, "fresh_days"),
        cards_per_section=int(_positive(section.get("cards_per_section"), base.cards_per_section, "cards")),
        race_close_gap=_positive(section.get("race_close_gap"), base.race_close_gap, "race_close_gap"),
        dependent_weight=_positive(section.get("dependent_weight"), base.dependent_weight, "dependent_weight"),
        faction_weight=_positive(section.get("faction_weight"), base.faction_weight, "faction_weight"),
        target_weight=_positive(section.get("target_weight"), base.target_weight, "target_weight"),
        target_power_weight=_positive(
            section.get("target_power_weight"), base.target_power_weight, "target_power_weight"
        ),
        state_weights=_weights(section.get("state_weights"), base.state_weights, "[strategy] state_weights"),
        bgs=bgs,
    )


def _names(value: Any) -> tuple[str, ...]:
    """Liste de chaînes d'un champ TOML, vide si le champ manque ou n'est pas une liste."""
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value if str(item))


def _squadron(section: Any) -> dict[str, SquadronAdvantage]:
    """Avantages d'escadron de `[squadron.advantages]`, dans l'ordre du fichier."""
    advantages = (section or {}).get("advantages") if isinstance(section, dict) else None
    out: dict[str, SquadronAdvantage] = {}
    if not isinstance(advantages, dict):
        return out
    for key, entry in advantages.items():
        if not isinstance(entry, dict):
            continue
        out[str(key)] = SquadronAdvantage(
            key=str(key),
            detail=str(entry.get("detail", "")),
            detail_en=str(entry.get("detail_en", "")),
            effect=str(entry.get("effect", "")),
            value=_number(entry.get("value"), 0.0),
            faction=bool(entry.get("faction", False)),
            control_points=bool(entry.get("control_points", True)),
            discount=_number(entry.get("discount"), 0.0),
        )
    return out


def _price_decay(table: dict[str, Any] | None) -> PriceDecay:
    """Table mesurée de l'usure des prix (`data/price_decay.toml`) : niveau -> paliers (heures, part, relevés)."""
    table = table or {}
    defaults = PriceDecay()
    levels: dict[str, list[tuple[int, float, int]]] = {}
    for level in ("boosted", "ordinary", "collapsed"):
        section = table.get(level)
        if not isinstance(section, dict):
            continue
        steps: list[tuple[int, float, int]] = []
        for key, entry in section.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("median"), int | float):
                continue
            name = str(key)
            if not name.startswith("h") or not name[1:].isdigit():
                continue
            steps.append((int(name[1:]), float(entry["median"]), int(entry.get("n", 0))))
        if steps:
            levels[level] = sorted(steps)
    return PriceDecay(
        levels=levels,
        measured=str(table.get("measured", "")),
        observations=int(_number(table.get("observations"), 0)),
        min_samples=int(_number(table.get("min_samples"), defaults.min_samples)),
        boosted_level=_number(table.get("boosted_level"), defaults.boosted_level),
        collapsed_level=_number(table.get("collapsed_level"), defaults.collapsed_level),
    )


def _combat(table: Any) -> CombatRules:
    """Parse optional combat policy without inventing a recognised family."""
    defaults = CombatRules()
    if table is None:
        return defaults
    if not isinstance(table, dict):
        raise ValueError("[combat] must be a table")
    numbers: dict[str, int] = {}
    families: dict[str, tuple[str, ...]] = {}
    for name in (
        "history_days",
        "max_events",
        "max_association_links",
        "max_payload_bytes",
        "max_total_payload_bytes",
        "max_counter_block_events",
    ):
        value = table.get(name, getattr(defaults, name))
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"[combat] {name} must be a positive integer")
        numbers[name] = value
    for name in ("cz_type_prefixes", "weapon_families", "nonweapon_families"):
        values = table.get(name, [])
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value.strip() or value != value.strip() for value in values
        ):
            raise ValueError(f"[combat] {name} must be a list of non-empty technical keys")
        if len({value.casefold() for value in values}) != len(values):
            raise ValueError(f"[combat] {name} has duplicate keys")
        families[name] = tuple(values)
    weapons = {value.casefold() for value in families["weapon_families"]}
    nonweapons = {value.casefold() for value in families["nonweapon_families"]}
    if any(a == b or a.startswith(b + "_") or b.startswith(a + "_") for a in weapons for b in nonweapons):
        raise ValueError("[combat] weapon and nonweapon families overlap")
    return CombatRules(**numbers, **families)


def _bgs_fields(value: Any, path: str, required: set[str], optional: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{path} must be a table with string keys")
    if required - value.keys() or value.keys() - required - (optional or set()):
        raise ValueError(f"{path} has missing or unsupported fields")
    return value


def _bgs_text(value: Any, path: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or value != value.strip() or (not empty and not value):
        raise ValueError(f"{path} must be a {'possibly empty' if empty else 'non-empty'} string")
    return value


def _bgs_id(value: Any, path: str, prefix: str) -> str:
    value = _bgs_text(value, path)
    if not value.startswith(f"BGO-{prefix}") or len(value) != 7 or not value[5:].isascii() or not value[5:].isdigit():
        raise ValueError(f"{path} must be a BGO-{prefix} identifier with two digits")
    return value


def _bgs_strings(value: Any, path: str, prefix: str = "") -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{path} must be a list of strings")
    result = tuple(_bgs_id(item, path, prefix) if prefix else _bgs_text(item, path) for item in value)
    if len(set(result)) != len(result):
        raise ValueError(f"{path} has duplicate identifiers")
    return result


def _bgs_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{path} must be a finite number")
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(f"{path} must be a finite number") from error
    if not math.isfinite(result):
        raise ValueError(f"{path} must be a finite number")
    return result


def _bgs_date(value: Any, path: str, *, unknown: bool = False) -> str:
    value = _bgs_text(value, path, empty=unknown)
    if unknown and not value:
        return value
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise ValueError(f"{path} must be an ISO calendar date")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{path} must be an ISO calendar date") from error
    return value


def _bgs_goal_rules(section: Any) -> BgsGoalRules:
    """Parse the optional sourced rulebook without filling in game or policy values."""
    if section is None:
        return BgsGoalRules()
    root = _bgs_fields(
        section,
        "[bgs.goals]",
        {"version", "state_family", "modes", "claims", "states", "actions"},
        {"policy"},
    )
    if type(root["version"]) is not int or root["version"] != 1:
        raise ValueError("[bgs.goals] has an unsupported version")
    family = _bgs_text(root["state_family"], "[bgs.goals] state_family")
    if family != "bgs_state":
        raise ValueError("[bgs.goals] state_family must name the BGS state registry")
    modes = _bgs_strings(root["modes"], "[bgs.goals] modes")
    supported_modes = {
        "avoid_conflict",
        "prepare_conflict",
        "favor_state",
        "resolve_state",
        "observe_state",
        "maintain_influence",
    }
    if not modes or set(modes) - supported_modes:
        raise ValueError("[bgs.goals] modes contains an unsupported goal mode")
    policy = _bgs_fields(
        root.get("policy", {}),
        "[bgs.goals.policy]",
        set(),
        {
            "stale_hours",
            "warning_margin",
            "warning_margin_kind",
            "warning_margin_is_trigger",
            "source_specific_freshness_required",
        },
    )
    stale = _bgs_number(policy["stale_hours"], "[bgs.goals.policy] stale_hours") if "stale_hours" in policy else None
    margin = (
        _bgs_number(policy["warning_margin"], "[bgs.goals.policy] warning_margin")
        if "warning_margin" in policy
        else None
    )
    if stale is not None and stale <= 0:
        raise ValueError("[bgs.goals.policy] stale_hours must be positive")
    if margin is not None and not 0 <= margin <= 1:
        raise ValueError("[bgs.goals.policy] warning_margin must be a fraction")
    if "warning_margin_kind" in policy and policy["warning_margin_kind"] != "policy":
        raise ValueError("[bgs.goals.policy] warning_margin must remain policy")
    for name, expected in (("warning_margin_is_trigger", False), ("source_specific_freshness_required", True)):
        if name in policy and (type(policy[name]) is not bool or policy[name] is not expected):
            raise ValueError(f"[bgs.goals.policy] {name} has an unsupported policy value")
    for name in ("claims", "states", "actions"):
        if not isinstance(root[name], dict) or any(not isinstance(key, str) for key in root[name]):
            raise ValueError(f"[bgs.goals.{name}] must be a table with string keys")
    claims: list[BgsGoalClaim] = []
    claim_fields = {"source_id", "url", "published_on", "read_on", "status", "locator", "scope_limit"}
    for key, value in root["claims"].items():
        path = f"[bgs.goals.claims.{key}]"
        id = _bgs_id(key, path, "R")
        row = _bgs_fields(value, path, claim_fields, {"id", "value", "comparison", "confirmed"})
        if "id" in row and row["id"] != id:
            raise ValueError(f"{path} has a mismatched identifier")
        source = _bgs_text(row["source_id"], f"{path} source_id")
        if not source.isascii() or not source.replace("_", "").isalnum():
            raise ValueError(f"{path} source_id must be a technical identifier")
        url = _bgs_text(row["url"], f"{path} url")
        try:
            parts = urlsplit(url)
            valid_url = (
                parts.scheme == "https"
                and bool(parts.hostname)
                and parts.username is None
                and parts.password is None
                and not any(char.isspace() for char in url)
            )
            _ = parts.port
        except ValueError as error:
            raise ValueError(f"{path} url must be a public HTTPS source URL") from error
        if not valid_url:
            raise ValueError(f"{path} url must be a public HTTPS source URL")
        published = _bgs_date(row["published_on"], f"{path} published_on", unknown=True)
        read = _bgs_date(row["read_on"], f"{path} read_on")
        if published and published > read:
            raise ValueError(f"{path} published_on is later than read_on")
        confirmed = row.get("confirmed", False)
        if type(confirmed) is not bool:
            raise ValueError(f"{path} confirmed must be a boolean")
        number = _bgs_number(row["value"], f"{path} value") if row.get("value") is not None else None
        claims.append(
            BgsGoalClaim(
                id,
                source,
                url,
                published,
                read,
                _bgs_text(row["status"], f"{path} status"),
                _bgs_text(row["locator"], f"{path} locator"),
                _bgs_text(row["scope_limit"], f"{path} scope_limit"),
                number,
                _bgs_text(row.get("comparison", ""), f"{path} comparison", empty=True),
                confirmed,
            )
        )
    states: list[StateKnowledge] = []
    state_fields = {
        "knowledge",
        "dimension",
        "favor",
        "resolve",
        "favor_direction",
        "action_ids",
        "claim_ids",
        "reason_ids",
    }
    for key, value in root["states"].items():
        path = f"[bgs.goals.states.{key}]"
        _bgs_text(key, path)
        row = _bgs_fields(value, path, state_fields, {"key", "conflict_type", "continued_support_state"})
        if "key" in row and row["key"] != key:
            raise ValueError(f"{path} has a mismatched state key")
        if row["knowledge"] not in ("rules_known", "effects_only", "insufficient"):
            raise ValueError(f"{path} has an unsupported knowledge value")
        if type(row["favor"]) is not bool or type(row["resolve"]) is not bool:
            raise ValueError(f"{path} capabilities must be booleans")
        direction = row["favor_direction"]
        if type(direction) is not int or direction not in (-1, 0, 1) or (not row["favor"] and direction != 0):
            raise ValueError(f"{path} has an unsupported favor direction")
        states.append(
            StateKnowledge(
                key,
                row["knowledge"],
                _bgs_text(row["dimension"], f"{path} dimension"),
                row["favor"],
                row["resolve"],
                direction,
                _bgs_strings(row["action_ids"], f"{path} action_ids", "A"),
                _bgs_strings(row["claim_ids"], f"{path} claim_ids", "R"),
                _bgs_strings(row["reason_ids"], f"{path} reason_ids", "M"),
                _bgs_text(row["conflict_type"], f"{path} conflict_type") if "conflict_type" in row else None,
                _bgs_text(row["continued_support_state"], f"{path} continued_support_state")
                if "continued_support_state" in row
                else None,
            )
        )
    actions: list[BgsGoalActionRule] = []
    action_fields = {
        "dimension",
        "direction",
        "beneficiary_role",
        "victim_role",
        "requires",
        "claim_ids",
        "message_id",
        "warning_ids",
    }
    for key, value in root["actions"].items():
        path = f"[bgs.goals.actions.{key}]"
        id = _bgs_id(key, path, "A")
        row = _bgs_fields(value, path, action_fields, {"id"})
        if "id" in row and row["id"] != id:
            raise ValueError(f"{path} has a mismatched identifier")
        if type(row["direction"]) is not int or row["direction"] not in (-1, 0, 1):
            raise ValueError(f"{path} has an unsupported direction")
        actions.append(
            BgsGoalActionRule(
                id,
                _bgs_text(row["dimension"], f"{path} dimension"),
                row["direction"],
                _bgs_text(row["beneficiary_role"], f"{path} beneficiary_role", empty=True),
                _bgs_text(row["victim_role"], f"{path} victim_role", empty=True),
                _bgs_strings(row["requires"], f"{path} requires"),
                _bgs_strings(row["claim_ids"], f"{path} claim_ids", "R"),
                _bgs_id(row["message_id"], f"{path} message_id", "M"),
                _bgs_strings(row["warning_ids"], f"{path} warning_ids", "M"),
            )
        )
    claim_ids = {row.id for row in claims}
    action_ids = {row.id for row in actions}
    conflict_types = [row.conflict_type for row in states if row.conflict_type is not None]
    if len(set(conflict_types)) != len(conflict_types):
        raise ValueError("[bgs.goals] has duplicate conflict types")
    if any(set(row.claim_ids) - claim_ids for row in (*states, *actions)):
        raise ValueError("[bgs.goals] references an unknown claim")
    if any(set(row.action_ids) - action_ids for row in states):
        raise ValueError("[bgs.goals] references an unknown action")
    state_keys = {row.key for row in states}
    if any(
        row.continued_support_state is not None
        and (len(row.continued_support_state.encode("utf-8")) > 64 or row.continued_support_state not in state_keys)
        for row in states
    ):
        raise ValueError("[bgs.goals] references an unknown continued support state")
    canonical = json.dumps(root, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    stamp = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return BgsGoalRules(1, family, modes, stale, margin, tuple(claims), tuple(states), tuple(actions), stamp)


def parse_rules(
    data: dict[str, Any],
    asteroid_data: dict[str, Any] | None = None,
    state_data: dict[str, Any] | None = None,
    hotspot_data: dict[str, Any] | None = None,
    decay_data: dict[str, Any] | None = None,
    priors_data: dict[str, Any] | None = None,
) -> GameRules:
    bgs = data.get("bgs", {})
    if not isinstance(bgs, dict):
        raise ValueError("[bgs] must be a table")
    if "goals" in bgs and bgs["goals"] is None:
        raise ValueError("[bgs.goals] must be a table")
    powerplay = data.get("powerplay") if isinstance(data.get("powerplay"), dict) else {}
    cooldown = None
    if "pledge_cooldown_days" in powerplay:
        days = powerplay["pledge_cooldown_days"]
        if not isinstance(days, list) or len(days) != 2 or any(type(day) is not int or day < 1 for day in days):
            raise ValueError("powerplay.pledge_cooldown_days requires two positive integers")
        cooldown = (days[0], days[1])
    hq_raw = powerplay.get("headquarters") if isinstance(powerplay.get("headquarters"), dict) else {}
    headquarters = {str(canonical_power(power)): str(system) for power, system in hq_raw.items()}
    bonuses_raw = powerplay.get("bonuses") if isinstance(powerplay.get("bonuses"), dict) else {}
    bonuses = {
        str(canonical_power(power) or power): {
            str(activity): float(value)
            for activity, value in values.items()
            if isinstance(value, int | float) and not isinstance(value, bool)
        }
        for power, values in bonuses_raw.items()
        if isinstance(values, dict)
    }
    vulnerable_raw = powerplay.get("vulnerabilities") if isinstance(powerplay.get("vulnerabilities"), dict) else {}
    vulnerable_powers = vulnerable_raw.get("powers") if isinstance(vulnerable_raw.get("powers"), dict) else {}
    vulnerabilities = {
        str(canonical_power(power) or power): tuple(str(a) for a in activities)
        for power, activities in vulnerable_powers.items()
        if isinstance(activities, list)
    }
    multiplier = vulnerable_raw.get("multiplier", 1.0)
    if not isinstance(multiplier, int | float) or isinstance(multiplier, bool) or multiplier <= 0:
        raise ValueError(f"[powerplay.vulnerabilities] multiplier invalide : {multiplier!r}")
    ethos_raw = powerplay.get("ethos") if isinstance(powerplay.get("ethos"), dict) else {}
    ethos_multiplier = ethos_raw.get("multiplier", 1.0)
    if not isinstance(ethos_multiplier, int | float) or isinstance(ethos_multiplier, bool) or ethos_multiplier <= 0:
        raise ValueError(f"[powerplay.ethos] multiplier invalide : {ethos_multiplier!r}")
    ethos_powers = {
        str(activity): {
            str(kind): tuple(str(canonical_power(p) or p) for p in powers)
            for kind, powers in by_kind.items()
            if isinstance(powers, list)
        }
        for activity, by_kind in ethos_raw.items()
        if isinstance(by_kind, dict)
    }
    carrier = data.get("stronghold_carrier") if isinstance(data.get("stronghold_carrier"), dict) else {}
    mining = data.get("mining") if isinstance(data.get("mining"), dict) else {}
    sources: dict[str, str] = {}
    if isinstance(targets_source := powerplay.get("activity_targets_source"), str) and targets_source.strip():
        sources["activity_targets"] = targets_source.strip()
    rings, frequency, hotspots, prices = _asteroid_table((asteroid_data or {}).get("commodities"))
    unverified = _wiki_methods((asteroid_data or {}).get("commodities") or {}, mining, rings)
    if asteroid_data:
        sources["asteroid"] = str(asteroid_data.get("source", ""))
        sources["asteroid_fetched"] = str(asteroid_data.get("fetched", ""))
        sources["asteroid_price_date"] = str(asteroid_data.get("price_date", ""))
    # surcharges locales : mêmes clés, elles remplacent la marchandise entière
    extra_rings, extra_frequency, extra_hotspots, extra_prices = _asteroid_table(mining.get("asteroid"))
    for symbol, per_ring in extra_rings.items():
        rings[symbol] = per_ring
        unverified.pop(symbol, None)
        marked = mining["asteroid"][symbol].get("unverified")
        for klass, methods in marked.items() if isinstance(marked, dict) else ():
            if not isinstance(methods, list):
                continue
            unknown = tuple(m for m in per_ring.get(klass, ()) if m in methods)
            if unknown:
                unverified.setdefault(symbol, {})[klass] = unknown
    for symbol, values in extra_frequency.items():
        frequency.setdefault(symbol, {}).update(values)
    hotspots |= extra_hotspots
    prices.update(extra_prices)
    res_levels_raw = data.get("res_levels") if isinstance(data.get("res_levels"), dict) else {}
    res_yield_raw = data.get("res_yield") if isinstance(data.get("res_yield"), dict) else {}
    tools_raw = mining.get("tools") if isinstance(mining.get("tools"), dict) else {}
    measured = _measured_priors(priors_data)
    return GameRules(
        schema_version=int(data.get("schema_version", 1)),
        pledge_cooldown_days=cooldown,
        reference_date=str(data.get("reference_date", "")),
        hostile_states=tuple(
            str(s) for s in powerplay.get("hostile_states") or ("Exploited", "Fortified", "Stronghold")
        ),
        frontline_states=tuple(str(s) for s in powerplay.get("frontline_states") or ("Fortified", "Stronghold")),
        merits_per_control_point=float(powerplay.get("merits_per_control_point") or 4.6),
        headquarters=headquarters,
        exclude_stronghold_carrier=bool(carrier.get("exclude_when_present", True)),
        carrier_only_in_stronghold=bool(carrier.get("only_in_stronghold", True)),
        carrier_min_spacing_ly=float(carrier.get("min_spacing_ly") or 30.0),
        carrier_stronghold_share=float(carrier.get("stronghold_share") or 0.25),
        asteroid=rings,
        unverified_methods=unverified,
        frequency=frequency,
        hotspots=frozenset(hotspots) | frozenset(measured.hotspots),  # la table, et les hotspots relevés (D164)
        gal_avg=prices,
        planetary=_planetary_table(mining.get("planetary")),
        prospecting=_prospecting(mining.get("prospecting")),
        res_levels={str(k): str(v) for k, v in res_levels_raw.items()},
        sources=sources,
        verification=_verification(data.get("verification")),
        score=_score(data.get("score")),
        bonuses=bonuses,
        mining_rules=_mining_rules(powerplay.get("mining")),
        drones=_drones(mining.get("drones")),
        rhino=_rhino(mining.get("rhino")),
        mixed_hold=_mixed_hold(mining.get("mixed_hold")),
        res_yield={
            str(level): float(value)
            for level, value in res_yield_raw.items()
            if isinstance(value, int | float) and not isinstance(value, bool)
        },
        tools={str(family): _mining_tool(entry) for family, entry in tools_raw.items()},
        hull_pads={model: pad for pad, models in mining.get("hull_pads", {}).items() for model in models},
        mining_vehicle_hangars={key: tuple(prefixes) for key, prefixes in mining.get("vehicle_hangars", {}).items()},
        mining_refits={
            model: tuple(sorted(equipment.items())) for model, equipment in mining.get("refits", {}).items()
        },
        vulnerabilities=vulnerabilities,
        activities=_activities(powerplay),
        followed_faction_note=str((powerplay.get("followed_faction") or {}).get("provisional", "")),
        power_kills=_power_kills(powerplay.get("power_kills")),
        control=_control(powerplay.get("control")),
        strategy=_strategy(data.get("strategy")),
        loops=_loops(powerplay.get("loops")),
        focus=_focus(powerplay.get("focus")),
        vulnerability_multiplier=float(multiplier),
        ethos_powers=ethos_powers,
        ethos_multiplier=float(ethos_multiplier),
        state_prices=_state_prices(data.get("market"), state_data),
        hotspot_rings=_hotspot_rings(hotspot_data),
        measured_priors=measured,
        price_decay=_price_decay(decay_data),
        squadron=_squadron(data.get("squadron")),
        combat=_combat(data.get("combat")),
        bgs_goals=_bgs_goal_rules(bgs.get("goals")),
        criminal_port_governments=_names(bgs.get("criminal_port_governments")),
        lawful_port_governments=_names(bgs.get("lawful_port_governments")),
    )


def _read_packaged(name: str, optional: bool = False) -> dict[str, Any]:
    entry = resources.files("emerit").joinpath(f"data/{name}")
    if optional and not entry.is_file():
        return {}
    return tomllib.loads(entry.read_text(encoding="utf-8"))


def load_rules(path: Path | None = None) -> GameRules:
    """Charge les règles ; `path` remplace `game_rules.toml`, les tables mesurées (astéroïdes, prix par état BGS)
    restent celles embarquées."""
    if path is not None:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    else:
        data = _read_packaged("game_rules.toml")
    rules = parse_rules(
        data,
        _read_packaged("asteroid_mining.toml"),
        _read_packaged("state_prices.toml"),
        _read_packaged("hotspot_rings.toml"),
        _read_packaged("price_decay.toml"),
        _read_packaged("measured_priors.toml", optional=True),
    )
    prose.record_loaded_rules(rules, bundled=path is None)
    return rules
