# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Table de candidats Undermining : univers, preuves, statuts explicites, score indicatif et rendu.

Mining estimates use the selling price at a station that admits the ship and the ore its equipment can
extract at the site. The age of a quote and the evidence about the site affect the estimate.

Le site est l'anneau qui porte le RES : celui de tes drops (journaux) ou celui que nomme une liste
communautaire. À défaut, les anneaux planétaires du système servent de repli et l'ambiguïté passe dans
la liste de vérification ; les ceintures d'astéroïdes des étoiles ne sont jamais des sites. Un candidat
n'est « recommandable » que si l'absence de carrier forteresse a été vérifiée sur place et que rien ne
reste à contrôler. Un objectif communautaire qui dope un prix est signalé, jamais scoré.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import copy, deepcopy
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from functools import cache, partial
from itertools import islice
from pathlib import Path
from typing import Any, NamedTuple

from emerit import (
    applied_rules,
    checks,
    ground,
    local_ranking_scope,
    market_selection,
    mining_attribution,
    mining_loops,
    rank_prose,
    ranking_refresh,
    rare_eligibility,
    ship_role_reader,
    ship_roles,
    terms,
    trials,
)
from emerit import loops as power_loops
from emerit import rank_prose as prose
from emerit import score as scoring
from emerit.bgs import (
    bgs_state,
    bgs_states,
    jurisdiction_detail_msg,
    jurisdiction_msg,
    jurisdiction_warning,
    of_name,
    same_faction,
    state_label,
    states_label,
)
from emerit.catalog import MINEABLE_COMMODITIES, PAD_RANK, classify_station, is_megaship, is_orbital_port, ship_name
from emerit.config import Settings
from emerit.i18n import N_, Lang, Nn_, tr
from emerit.msg import Arg, Ctx, Day, Msg, Of, Plural, Rule, Term
from emerit.powerplay import (
    activity_for,
    can_acquire,
    canonical_power,
    cycle_start,
    iso_utc,
    now_iso,
    parse_timestamp,
    stored_powers,
)
from emerit.prospect_aggregate import ProspectAggregate
from emerit.ring_hotspots import is_ring
from emerit.ring_hotspots import read as _hotspots
from emerit.ring_hotspots import ring_key as ring_key
from emerit.rules import (
    ASTEROID_METHODS,
    CONVERSION_EPSILON,
    METHOD_LABELS,
    METHODS,
    MINING_ACTIVITY,
    PENALTY_LEVELS,
    RES_RANK,
    Activity,
    DownwardPrice,
    FocusRules,
    GameRules,
    StatePrices,
    VerificationRules,
    current_squadron,
    merits_with_advantage,
    methods_label,
    normalize_reserve,
    normalize_ring_class,
    squadron_at,
)
from emerit.storage import faction_states, repo
from emerit.storage.schema import HIGH_BID_INDEX_FLOOR

# Périmètre de la table : un choix d'Emerit, pas une règle du jeu. La table est née pour la sape par le minage ;
# elle chiffre aujourd'hui toute activité qui paie dans un système (renforcement, sape, acquisition), le minage d'un
# système inoccupé compris depuis le 2 octobre 2026 : minerai extrait dans un appui de ta puissance, vendu ici.
MODE = "undermining"
PACE_EVERY = 20  # systèmes évalués entre deux appels du rythme (`generate(pace=...)`)
STATUS_ORDER = {"recommandable": 0, "à vérifier": 1, "exclu": 2}
# Mots affichés des statuts et des verdicts : seul ce que le joueur lit
# change. Les clés restent en base, dans le code, les filtres mémorisés et les couleurs (`sheet.STATUS_TONES`,
# `theme.STATUS`), qui se choisissent d'après la clé, jamais d'après le mot.
STATUS_LABELS = {
    "recommandable": N_("vérifié"),
    "à vérifier": N_("à confirmer sur place"),
    "exclu": N_("écarté"),
}
VERDICT_LABELS = {
    "STOP": N_("VENDRE"),
    "NEXT": N_("CHANGER D'ANNEAU"),
    "EXPLOITER": N_("CONTINUER"),
    "RESTE": N_("CONTINUER"),
    "EXCLU": N_("À ÉVITER"),
}
# état d'un verdict d'anneau (`verdict()`) -> sa clé
RING_VERDICT_KEYS = {"next": "NEXT", "stay": "RESTE"}


def _status_for_checks(checklist: Sequence[Any]) -> str:
    """Choose the stored status of an eligible destination from its remaining checks."""
    return "à vérifier" if checklist else "recommandable"


def status_label(key: str | None, *, ui_lang: Lang | None = None) -> str:
    """Mot affiché d'un statut ou d'un verdict, dans la langue de l'interface ; une autre valeur passe telle quelle
    (une gravité, « ? »)."""
    text = str(key or "")
    label = STATUS_LABELS.get(text) or VERDICT_LABELS.get(text)
    return (tr(label) if ui_lang is None else ui_lang.tr(label)) if label else text


def status_title(key: str | None, *, ui_lang: Lang | None = None) -> str:
    """Le même mot, capitale en tête : « Écarté », « À confirmer sur place »."""
    text = status_label(key) if ui_lang is None else status_label(key, ui_lang=ui_lang)
    return text[:1].upper() + text[1:]


# activités qu'Emerit sait chiffrer aujourd'hui ; les autres attendent une mesure
DEFAULT_ACTIVITIES = frozenset({"sell_mined_resources", "bounty_hunting"})
# toutes celles qu'Emerit sait chiffrer en mérites par heure : ce sont elles que la barre propose. Le transport de
# marchandises Powerplay et le marché inondé se chiffrent sur une boucle départ ⇄ cible (`loops`), et leur boucle
# combinée compte quand les deux sont cochées
SCOREABLE_ACTIVITIES = (
    "sell_mined_resources",
    "bounty_hunting",
    "power_kills",
    "commit_crimes",
    "holoscreen_hacking",
    "scan_datalinks",
    "scan_ships_wakes",
    power_loops.TRANSPORT,
    power_loops.FLOOD,
)
# Les noms des activités (et leur forme courte : cases de l'écran Destinations, colonne « Activité »), des effets, des
# marchandises, des sites, des classes d'anneau et de corps sont des termes du jeu (`emerit.terms`). La prose rangée
# avec un classement se compose dans les termes actifs à son début (`generate`, `terms.using`), que ses paramètres
# gardent (`TERMS_PARAMETER`) : la pastille de fraîcheur dit quand ils ont changé depuis.
TERMS_PARAMETER = "terms"
# états opérationnels de station qui empêchent d'y vendre (le marché est fermé ou inaccessible)
DAMAGED_STATION_STATES = frozenset({"Damaged", "DamagedHuman", "UnderRepairs", "UnderAttack"})
Goals = Mapping[tuple[str, str], dict[str, Any]]


def res_text(level: str | None, lang: str | None = None) -> str:
    """« RES [Danger] », « RES simple » (client français), « RES HAZ » (client anglais) : un niveau de RES dans une
    phrase d'Emerit, par la forme courte de son terme (le nom entier du site, « Site d'extraction de ressources
    [Danger] », va dans les fiches et l'infobulle)."""
    return prose.text(N_("RES {0}"), _rank_native(prose.term("site", level, lang, short=True), ""))


def ground_text(site: str | None, lang: str | None = None) -> str:
    """Le terrain d'une chasse, tel que le score le nomme : un RES (`res_text`), ou la balise de navigation d'un
    système sans RES relevé."""
    if site in ("nav_beacon", "compromised_nav_beacon"):
        return prose.text(N_("{0}, sans RES relevé"), _rank_native(prose.term("site", site, lang), ""))
    return res_text(site, lang)


def ring_class_text(
    klass: str | None, lang: str | None = None, *, short: bool = False, ui_lang: Lang | None = None
) -> str:
    """La classe d'un anneau (« métallique », « Metallic »), « classe inconnue » sans classe."""
    if ui_lang is not None:
        return terms.term("ring_class", klass, lang, short=short) if klass else ui_lang.tr(N_("classe inconnue"))
    return prose.term("ring_class", klass, lang, short=short) if klass else prose.text(N_("classe inconnue"))


def body_class_text(
    klass: str | None, lang: str | None = None, *, short: bool = False, ui_lang: Lang | None = None
) -> str:
    """La classe d'un corps posable (« rocheux », « Rocky body »), « classe inconnue » sans classe."""
    if ui_lang is not None:
        return terms.term("body_class", klass, lang, short=short) if klass else ui_lang.tr(N_("classe inconnue"))
    return prose.term("body_class", klass, lang, short=short) if klass else prose.text(N_("classe inconnue"))


def effect_text(
    effect: str | None, lang: str | None = None, *, short: bool = False, ui_lang: Lang | None = None
) -> str:
    """Un effet Powerplay dans une phrase (« déstabilisation », « Undermining ») ; « effet inconnu » sans effet."""
    if ui_lang is not None:
        return terms.term("effect", effect, lang, short=short) if effect else ui_lang.tr(N_("effet inconnu"))
    return prose.term("effect", effect, lang, short=short) if effect else prose.text(N_("effet inconnu"))


def _activity_name(activity: Activity) -> str:
    """Le nom d'une activité dans la prose d'un classement (les termes de `generate`)."""
    return prose.term("activity", activity.key)


def _advantage_name(key: str) -> str:
    """Le nom d'un avantage d'escadron, après « principal : » : le terme tel que le panneau l'écrit (jamais mis en
    minuscules : « Gains de distinction des luttes d'influence galactiques »)."""
    return prose.term("squadron_advantage", key)


@dataclass(slots=True)
class Candidate:
    system_address: int | None
    system_name: str
    status: str = "à vérifier"
    score: float = 0.0
    controlling_power: str | None = None
    powerplay_state: str | None = None
    pp_observed_at: str | None = None
    best_commodity: str | None = None
    best_sell_price: int | None = None
    best_demand: int | None = None
    best_station: str | None = None
    best_station_pad: str | None = None
    best_price_observed_at: str | None = None
    res_level: str | None = None
    res_source: str | None = None
    res_seen_at: str | None = None
    ring_classes: list[str] = field(default_factory=list)
    carrier_status: str = "inconnu"
    distance_ly: float | None = None
    reasons: list[str] = field(default_factory=list)
    checklist: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    verified: list[str] = field(default_factory=list)
    check_points: list[checks.Point] = field(default_factory=list)
    verified_points: list[checks.Point] = field(default_factory=list)
    reason_points: list[dict[str, str]] = field(default_factory=list)
    verification: dict[str, Any] = field(default_factory=dict)
    trials: int = 0
    tons_per_hour: float | None = None
    merits_per_ton: float | None = None
    merits_per_hour: float | None = None
    site_summary: str | None = None
    community_goal: dict[str, Any] | None = None
    best_share: float | None = None
    prospected: int = 0
    prospect_summary: str | None = None
    mining_methods: list[str] = field(default_factory=lambda: ["laser"])
    best_method: str | None = None
    best_prior: float | None = None
    best_hotspot: bool = False
    site_kind: str | None = None
    site_label: str | None = None
    planetary_summary: str | None = None
    # ce que compare la recherche « site » des Destinations : les noms des anneaux et des corps posables (jamais la
    # prose, où « RES [Riche] » ressemble à la classe « riche »), et les classes des corps par leurs clés (les deux
    # clients) ; None pour un classement d'avant, dont la prose se compare telle quelle
    site_names: list[str] | None = None
    body_classes: list[str] = field(default_factory=list)
    site_body_class: str | None = None  # la clé de la classe du corps retenu (minage planétaire)
    landable_bodies: int = 0
    locations_seen: int = 0
    # ciblage relevé par toi pour aujourd'hui, le jour du jeu (None : pas relevé)
    focused: bool | None = None
    merit_score: dict[str, Any] | None = None
    merits_per_hour_est: float | None = None
    score_confidence: str | None = None
    # activités cochées qui paient ici, la meilleure en tête : clé, libellé, mérites/h, confiance, détail
    activity_scores: list[dict[str, Any]] = field(default_factory=list)
    best_activity: str | None = None
    best_activity_label: str | None = None
    chosen_activities: list[str] = field(default_factory=list)  # les cases cochées pour cette ligne
    # contexte Powerplay : activité pour ta puissance, bonus, ligne de front, résistance propre
    pp_activity: str | None = None
    bonus: float = 0.0
    frontline_distance_ly: float | None = None
    frontline_system: str | None = None
    frontline_state: str | None = None
    population: int | None = None
    orbital_port: bool = False  # un port orbital : les holo-écrans s'y piratent
    megaship: bool = False  # un mégavaisseau : ses liaisons de données se scannent
    ssp: str | None = None
    bfp: str | None = None
    penalties_observed_at: str | None = None
    # ton relevé courant quand il date d'un état Powerplay que le système a quitté : {ssp, bfp, state, observed_at}.
    # Il n'étiquette plus le système (la SSP suit l'état) : `ssp` et `bfp` restent vides, le score prend l'estimation
    stale_penalties: dict[str, Any] | None = None
    # pénalités déduites de tes relevés quand ce système n'en a pas : jamais présentées comme relevées
    ssp_estimated: str | None = None
    bfp_estimated: str | None = None
    penalty_readings: int = 0
    # vulnérabilité de la puissance visée à la vente de minerai (Zemina Torval : ×1,5) et taux du système qui en
    # découle avec les pénalités, rapporté à la loi de base (colonne « Taux ») ; estimé quand les pénalités ne sont
    # ni mesurées ici (ventes, dons) ni apprises sur tes mesures
    vulnerability: float = 1.0
    # éthos de ta puissance pour la vente de minerai dans cet effet (renforcement chez Zemina Torval : ×1,5) : jamais
    # rangé dans `vulnerability`, qui ne vaut que contre la puissance visée
    ethos: float = 1.0
    # les pénalités SSP et BFP pèsent-elles ici ? En sape seulement (`GameRules.penalties_apply`) : ailleurs, un
    # relevé ancien reste lisible mais n'entre pas dans le score, et rien n'est deviné
    penalties_apply: bool = True
    system_factor: float | None = None
    system_factor_estimated: bool = True
    system_factor_detail: str | None = None
    # taux le plus haut possible (référence : Zemina Torval en SSP et BFP Standard), et avec le bonus ciblé
    system_factor_max: float | None = None
    system_factor_max_focused: float | None = None
    system_factor_max_label: str | None = None
    # recoupement : rendement du système d'après tes ventes, et celui qu'annoncent tes dons, avec leur nombre
    sales_ratio: float | None = None
    sales_samples: int = 0
    # ventes appariées faites ici dans un état Powerplay quitté depuis : hors du rendement mesuré, et dites
    sales_stale: int = 0
    donation_ratio: float | None = None
    donation_samples: int = 0
    # état BGS (faction contrôlante) et économie : Boom fait souvent monter les prix d'achat
    controlling_faction: str | None = None
    faction_state: str | None = None
    faction_states: list[str] = field(default_factory=list)
    economy: str | None = None
    station_state: str | None = None
    station_economy: str | None = None
    station_status: str | None = None
    security: str | None = None
    faction_pending_states: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Callers may copy candidates with Candidate(**asdict(candidate)).
        self.check_points = [
            checks.Point.from_dict(point) if isinstance(point, Mapping) else point for point in self.check_points
        ]
        self.verified_points = [
            checks.Point.from_dict(point) if isinstance(point, Mapping) else point for point in self.verified_points
        ]

    def add_check(
        self,
        text: str,
        *,
        label: str | None = None,
        detail: str = "",
        kind: str = "",
        automatic: bool = False,
        commands: tuple[str, ...] = (),
        verified: bool = False,
        mining: bool = False,
    ) -> checks.Point:
        """Record display parts and operational keys where the check is composed."""
        point = checks.Point(text, label if label is not None else text, detail, kind, automatic, commands, mining)
        (self.verified if verified else self.checklist).append(text)
        (self.verified_points if verified else self.check_points).append(point)
        return point

    @property
    def system_res_level(self) -> str | None:
        """Best hunting ground in the destination regardless of the selected mining ring."""
        return self.evidence.get("system_res_level", self.res_level)

    def add_reason(self, text: str, *, kind: str = "", first: bool = False) -> None:
        """Keep a reason's role beside its prose, including its original order."""
        point = {"text": text, "kind": kind}
        if first:
            self.reasons.insert(0, text)
            self.reason_points.insert(0, point)
        else:
            self.reasons.append(text)
            self.reason_points.append(point)

    @property
    def needs_enrichment(self) -> bool:
        """Vrai si un dump Spansh apporterait ce qui manque : anneaux, stations ou ordres d'achat."""
        return self.status != "exclu" and (
            not self.ring_classes
            or self.best_commodity is None
            or (
                self.pp_activity != "acquisition"
                and (self.evidence.get("mining_quote") or {}).get("laser_hotspot_status") == "unknown"
            )
            or ("planetary" in self.mining_methods and not self.landable_bodies)
        )

    def as_row(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = {
            **self.evidence,
            "alternatives": self.alternatives,
            "ring_classes": self.ring_classes,
            "res_source": self.res_source,
            "res_seen_at": self.res_seen_at,
            "verified": self.verified,
            "check_points": [point.as_dict() for point in self.check_points]
            if len(self.check_points) == len(self.checklist)
            else None,
            "verified_points": [point.as_dict() for point in self.verified_points]
            if len(self.verified_points) == len(self.verified)
            else None,
            "reason_points": self.reason_points if len(self.reason_points) == len(self.reasons) else None,
            "verification": self.verification,
            "site_summary": self.site_summary,
            # un dump Spansh apporterait ce qui manque : la tâche d'enrichissement relit ce drapeau dans la table
            "needs_enrichment": self.needs_enrichment,
            "community_goal": self.community_goal,
            "best_share": self.best_share,
            "best_prior": self.best_prior,
            "best_hotspot": self.best_hotspot,
            "best_method": self.best_method,
            "prospected": self.prospected,
            "prospect_summary": self.prospect_summary,
            "mining_methods": self.mining_methods,
            "site_kind": self.site_kind,
            "site_label": self.site_label,
            "planetary_summary": self.planetary_summary,
            "site_names": self.site_names,
            "body_classes": self.body_classes,
            "site_body_class": self.site_body_class,
            "landable_bodies": self.landable_bodies,
            "locations_seen": self.locations_seen,
            "focused": self.focused,
            "merit_score": self.merit_score,
            "merits_per_hour_est": self.merits_per_hour_est,
            "score_confidence": self.score_confidence,
            "activity_scores": self.activity_scores,
            "best_activity": self.best_activity,
            "best_activity_label": self.best_activity_label,
            "chosen_activities": self.chosen_activities,
            "pp_activity": self.pp_activity,
            "bonus": self.bonus,
            "frontline_distance_ly": self.frontline_distance_ly,
            "frontline_system": self.frontline_system,
            "frontline_state": self.frontline_state,
            "population": self.population,
            "orbital_port": self.orbital_port,
            "megaship": self.megaship,
            "ssp": self.ssp,
            "bfp": self.bfp,
            "penalties_observed_at": self.penalties_observed_at,
            "stale_penalties": self.stale_penalties,
            "ssp_estimated": self.ssp_estimated,
            "bfp_estimated": self.bfp_estimated,
            "penalty_readings": self.penalty_readings,
            "vulnerability": self.vulnerability,
            "ethos": self.ethos,
            "penalties_apply": self.penalties_apply,
            "system_factor": self.system_factor,
            "system_factor_estimated": self.system_factor_estimated,
            "system_factor_detail": self.system_factor_detail,
            "system_factor_max": self.system_factor_max,
            "system_factor_max_focused": self.system_factor_max_focused,
            "system_factor_max_label": self.system_factor_max_label,
            "sales_ratio": self.sales_ratio,
            "sales_samples": self.sales_samples,
            "sales_stale": self.sales_stale,
            "donation_ratio": self.donation_ratio,
            "donation_samples": self.donation_samples,
            "controlling_faction": self.controlling_faction,
            "faction_state": self.faction_state,
            "faction_states": self.faction_states,
            "economy": self.economy,
            "station_state": self.station_state,
            "station_economy": self.station_economy,
            "station_status": self.station_status,
            "security": self.security,
            "faction_pending_states": self.faction_pending_states,
            "trials": {
                "sessions": self.trials,
                "tons_per_hour": self.tons_per_hour,
                "merits_per_ton": self.merits_per_ton,
                "merits_per_hour": self.merits_per_hour,
            },
        }
        return data


_DISPLAY_FACTS = ("site_display", "rate_reference", "activity_display")
_CANDIDATE_HUMAN_FIELDS = (
    "reasons",
    "checklist",
    "verified",
    "site_summary",
    "prospect_summary",
    "planetary_summary",
    "site_label",
    "system_factor_detail",
    "system_factor_max_label",
    "best_activity_label",
)
_EVIDENCE_HUMAN_FIELDS = (
    *_CANDIDATE_HUMAN_FIELDS,
    "checklist_all",
    "checklist_mining",
    "drop_advice",
    "acquisition_block",
    "exclusion",
)


def _rank_leaf(value, context):
    """Render only a received message/argument, retaining opaque scalar types."""
    if _rank_is_owned(value):
        return prose.render(value, context)
    if type(value) is list:
        return [_rank_leaf(item, context) for item in value]
    if type(value) is tuple:
        return tuple(_rank_leaf(item, context) for item in value)
    return value


def _rank_fields(value, names, context):
    if type(value) is not dict:
        return value
    copied = value.copy()
    for name in names:
        if name in copied:
            copied[name] = _rank_leaf(copied[name], context)
    return copied


def _rank_records(value, names, context):
    if type(value) is list:
        return [_rank_fields(item, names, context) for item in value]
    if type(value) is tuple:
        return tuple(_rank_fields(item, names, context) for item in value)
    return value


def _rank_point(value, context):
    if type(value) is checks.Point:
        return replace(
            value,
            text=_rank_leaf(value.text, context),
            label=_rank_leaf(value.label, context),
            detail=_rank_leaf(value.detail, context),
        )
    return _rank_fields(value, ("text", "label", "detail"), context)


def _rank_points(value, context):
    if type(value) is list:
        return [_rank_point(item, context) for item in value]
    if type(value) is tuple:
        return tuple(_rank_point(item, context) for item in value)
    return value


def _rank_body(value, context):
    if type(value) is not dict or value.get("name") or value.get("body_id") is None:
        return value
    return _rank_fields(value, ("short",), context)


def _rank_options(value, context):
    if type(value) not in (list, tuple):
        return value
    records = []
    for item in value:
        copied = _rank_fields(item, ("reason", "weak"), context)
        if type(copied) is dict and "body" in copied:
            copied["body"] = _rank_body(copied["body"], context)
        records.append(copied)
    return tuple(records) if type(value) is tuple else records


def _rank_merit(value, context):
    copied = _rank_fields(value, ("notes",), context)
    if type(copied) is dict:
        for name in ("tons_per_hour", "merits_per_ton", "penalty"):
            if name in copied:
                copied[name] = _rank_fields(copied[name], ("detail",), context)
    return copied


def _rank_display(value, name, context):
    if name == "site_display":
        return _rank_fields(value, ("short",), context)
    if name == "activity_display" and type(value) is dict:
        return {key: _rank_fields(item, ("body", "warning"), context) for key, item in value.items()}
    return value


def _rank_evidence(value, context, display_facts):
    copied = _rank_fields(value, _EVIDENCE_HUMAN_FIELDS, context)
    if type(copied) is not dict:
        return copied
    for name in ("check_points", "verified_points", "check_points_all"):
        if name in copied:
            copied[name] = _rank_records(copied[name], ("text", "label", "detail"), context)
    for name, human_fields in (("reason_points", ("text",)), ("activity_scores", ("label", "detail"))):
        if name in copied:
            copied[name] = _rank_records(copied[name], human_fields, context)
    for name in ("alternatives", "rejected"):
        if name in copied:
            copied[name] = _rank_options(copied[name], context)
    if type(copied.get("ring_options")) is dict:
        rings = {}
        for key, item in copied["ring_options"].items():
            ring = _rank_fields(item, ("reason", "weak"), context)
            if type(ring) is dict and "options" in ring:
                ring["options"] = _rank_options(ring["options"], context)
            rings[key] = ring
        copied["ring_options"] = rings
    if type(copied.get("weak_rings")) is dict:
        copied["weak_rings"] = {key: _rank_leaf(item, context) for key, item in copied["weak_rings"].items()}
    if type(copied.get("bodies")) is list:
        copied["bodies"] = [_rank_body(item, context) for item in copied["bodies"]]
    if "merit_score" in copied:
        copied["merit_score"] = _rank_merit(copied["merit_score"], context)
    if "squadron" in copied:
        copied["squadron"] = _rank_fields(copied["squadron"], ("notes",), context)
    if "station_free" in copied:
        copied["station_free"] = _rank_fields(copied["station_free"], ("cause",), context)
    for name in _DISPLAY_FACTS:
        if display_facts and name in copied:
            copied[name] = _rank_display(copied[name], name, context)
        elif not display_facts:
            copied.pop(name, None)
    return copied


class _RankedCandidate(Candidate):
    """Private transport with captured terms; public dataclass schema unchanged."""

    __slots__ = ("_rank_terms_code",)

    def as_row(self) -> dict[str, Any]:
        return canonical_candidate(self, self._rank_terms_code).as_row()


def materialize_candidate(candidate, context, *, display_facts=True):
    """Copy native candidates only; a foreign object's own row protocol stays exact."""
    if type(candidate) not in (Candidate, _RankedCandidate):
        return candidate
    values = {item.name: getattr(candidate, item.name) for item in fields(Candidate)}
    for name in _CANDIDATE_HUMAN_FIELDS:
        values[name] = _rank_leaf(values[name], context)
    for name in ("check_points", "verified_points"):
        values[name] = _rank_points(values[name], context)
    values["reason_points"] = _rank_records(values["reason_points"], ("text",), context)
    values["activity_scores"] = _rank_records(values["activity_scores"], ("label", "detail"), context)
    values["alternatives"] = _rank_options(values["alternatives"], context)
    values["merit_score"] = _rank_merit(values["merit_score"], context)
    values["evidence"] = _rank_evidence(values["evidence"], context, display_facts)
    return Candidate(**values)


def canonical_candidate(candidate, terms_code):
    return materialize_candidate(candidate, prose.canonical(terms_code), display_facts=False)


def sheet_evidence(candidate, canonical, context):
    """Project native explanations for a fresh document with its own interface and game languages."""
    if type(candidate) not in (Candidate, _RankedCandidate):
        return canonical
    evidence = canonical.copy()
    if isinstance(evidence.get("merit_score"), dict) and isinstance(candidate.merit_score, dict):
        evidence["merit_score"] = _rank_merit(candidate.merit_score, context)
    squadron = candidate.evidence.get("squadron")
    if isinstance(evidence.get("squadron"), dict) and isinstance(squadron, dict):
        evidence["squadron"] = _rank_fields(squadron, ("notes",), context)
    if isinstance(evidence.get("reason_points"), list):
        evidence["reason_points"] = candidate.reason_points
    return evidence


def candidate_row(candidate, context):
    return materialize_candidate(candidate, context).as_row()


RANKING_PROJECTION_PARAMETER = repo.CANDIDATE_PROJECTION_PARAMETER
RANKING_PROJECTION_VERSION = repo.CANDIDATE_PROJECTION_VERSION
# Persisted lists, their complete row detail, SQL filters and Strategy consume
# these roots. Fresh sheets keep the full Candidate and its public row schema.
RANKING_PROJECTION_ROOTS = frozenset(
    """
    best_share best_prior best_hotspot best_method prospected prospect_summary
    mining_methods site_kind site_label planetary_summary site_names body_classes
    site_body_class landable_bodies locations_seen merit_score merits_per_hour_est
    score_confidence best_activity best_activity_label activity_scores chosen_activities
    pp_activity bonus frontline_distance_ly frontline_system frontline_state population
    ssp bfp penalties_observed_at stale_penalties ssp_estimated bfp_estimated
    penalty_readings penalties_apply vulnerability ethos system_factor best_merits_per_ton
    system_factor_estimated system_factor_detail system_factor_max
    system_factor_max_focused system_factor_max_label sales_ratio sales_samples sales_stale
    donation_ratio donation_samples controlling_faction faction_state faction_states economy
    station_state station_states station_state_at station_faction station_economy station_status
    state_prices cargo_capacity mining_capacity capacity_source security faction_pending_states
    hotspot_list hotspot_best overlaps overlap_best res_source res_seen_at hotspot_survey_complete
    alternatives ring_classes verified check_points verified_points reason_points verification
    site_summary community_goal trials needs_enrichment checklist_all checklist_mining
    check_points_all exclusion station_free site_display acquisition_source hotspots_by_ring
    carrier_blocks mining_basket_receipt unvalued_mining_history market_selection rate_reference role_fingerprint
    activity_ships mining_ship_options cargo_ship_options best_ship_sort system_res_level mining_quote
    quote_age_limits ground_routes laser_hotspot_absent activities_without_mining
    """.split()
)


FLEET_CATALOGUE_PARAMETER = "mining_ship_catalogue"
_SHIP_FIELDS = (
    "fingerprint",
    "assignment",
    "ship_key",
    "model",
    "name",
    "ident",
    "equipment",
    "at",
    "pad",
    "capacity",
    "capacity_source",
    "vehicle",
    "tools",
    "tool_counts",
    "equipment_source",
    "sort",
    "throughput_basis",
    "throughput_donors",
    "methods",
)
_SHIP_ESTIMATE_FIELDS = (
    "method",
    "commodity",
    "station",
    "sell_price",
    "source_system",
    "merits_per_hour",
    "confidence",
    "throughput",
    "throughput_source",
    "loop_share",
    "local_trip",
    "quote",
)


def recorded_ground_placement(value: Any, nominal: float | None) -> dict[str, Any] | None:
    """Read the rig scenarios recorded for one trip, including count-only estimates."""
    if not isinstance(value, dict) or "low_rate" not in value or "high_rate" not in value:
        return None
    if "conditional" in value and type(value["conditional"]) is not bool:
        return None
    low, middle, high = (value.get(key) for key in ("low_rigs", "rank_rigs", "high_rigs"))
    if type(low) is not int or type(high) is not int or type(middle) not in (int, float):
        return None
    if not 0 < low <= middle <= high:
        return None
    lower, upper = value.get("low_rate"), value.get("high_rate")
    if lower is None and upper is None:
        return value
    if any(type(rate) not in (int, float) or not math.isfinite(rate) for rate in (lower, nominal, upper)):
        return None
    if low == high and not lower == nominal == upper:
        return None
    return value if 0 <= lower <= nominal <= upper else None


class _FleetCatalogue:
    """Intern immutable outfit facts once per run while preserving each row's estimates."""

    def __init__(self):
        self.parameter = None
        self.index = {}

    def pack(self, options):
        if not options:
            return options
        if self.parameter is None:
            entries = sorted(
                ({key: option.get(key) for key in _SHIP_FIELDS} for option in options),
                key=lambda item: item["fingerprint"],
            )
            digest = _catalogue_digest(entries)
            # Oversized fleets may still fit as ordinary complete ranking rows.
            if digest is None:
                return options
            self.parameter = {"digest": digest, "entries": entries}
            self.index = {item["fingerprint"]: index for index, item in enumerate(entries)}
            if len(self.index) != len(entries):
                raise RankingDataRejected("Duplicate ranking outfit identity")
        values, quotes = [], []
        for item in options:
            index = self.index.get(item["fingerprint"])
            if index is None:
                raise RankingDataRejected("Ship configuration changed during ranking")
            reason = item.get("reason")
            if reason is not None:
                estimate = reason
            else:
                quote = item.get("quote")
                quote_index = None
                if quote is not None:
                    if quote not in quotes:
                        quotes.append(quote)
                    quote_index = quotes.index(quote)
                estimate = [item.get(key) for key in _SHIP_ESTIMATE_FIELDS[:-1]] + [quote_index]
                if item.get("ground_placement") is not None:
                    estimate.append(item["ground_placement"])
            values.append([index, estimate])
        return {"catalogue": self.parameter["digest"], "values": values, "quotes": quotes}


def _catalogue_digest(entries):
    encoded = json.dumps(entries, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) > RANKING_MAX_PARAMETERS_BYTES // 2:
        return None
    return hashlib.sha256(encoded).hexdigest()


def received_ship_catalogue(parameter):
    """Check the run's immutable catalogue once, before displaying a page."""
    if not isinstance(parameter, dict):
        return None
    entries = parameter.get("entries")
    if (
        not isinstance(entries, list)
        or not entries
        or not isinstance(parameter.get("digest"), str)
        or any(
            not isinstance(item, dict) or set(item) not in (set(_SHIP_FIELDS), set(_SHIP_FIELDS[:-1]))
            for item in entries
        )
        or any(("methods" in item) != ("methods" in entries[0]) for item in entries)
    ):
        return None
    try:
        actual = _catalogue_digest(entries)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None
    return parameter if actual == parameter["digest"] else None


def recorded_ship_options(packed, catalogue):
    """Expand only estimates sealed with these same historical ship identities."""
    if isinstance(packed, list):
        return packed
    if not isinstance(packed, dict) or catalogue is None or packed.get("catalogue") != catalogue["digest"]:
        return []
    values, entries = packed.get("values"), catalogue["entries"]
    if not isinstance(values, list) or len(values) != len(entries):
        return []
    quotes = packed.get("quotes", [])
    if not isinstance(quotes, list) or len(quotes) > len(entries) or any(not isinstance(q, dict) for q in quotes):
        return []
    result, seen = [], set()
    for row in values:
        if not isinstance(row, list) or len(row) != 2:
            return []
        key, estimate = row
        if type(key) is not int or not 0 <= key < len(entries) or key in seen:
            return []
        if isinstance(estimate, str):
            details = {"reason": estimate}
        elif isinstance(estimate, list):
            keys = _SHIP_ESTIMATE_FIELDS if "methods" in entries[key] else _SHIP_ESTIMATE_FIELDS[:-1]
            if len(estimate) == len(_SHIP_ESTIMATE_FIELDS) + 1 and "methods" in entries[key]:
                keys = (*keys, "ground_placement")
            if len(estimate) != len(keys):
                return []
            details = {**dict(zip(keys, estimate, strict=True)), "reason": None}
            if "ground_placement" in details and (
                details.get("method") != "planetary"
                or recorded_ground_placement(details["ground_placement"], details.get("merits_per_hour")) is None
            ):
                return []
            ref = details.get("quote")
            if ref is not None:
                if type(ref) is not int or not 0 <= ref < len(quotes):
                    return []
                quote = quotes[ref]
                if any(quote.get(key) != details.get(key) for key in ("station", "commodity", "sell_price")):
                    return []
                sibling = quote.get("sibling_price")
                if isinstance(sibling, dict) and "price_decay" in sibling:
                    worn = sibling["price_decay"]
                    if (
                        not isinstance(worn, dict)
                        or not sibling.get("seen_at")
                        or type(sibling.get("direct_price")) is not int
                        or sibling["direct_price"] != worn.get("seen_price")
                        or sibling["seen_at"] != worn.get("confirmed_at")
                        or quote.get("sell_price") != sibling.get("price")
                        or sibling.get("price") != worn.get("price")
                        or quote.get("direct_price") != sibling.get("seen_price")
                        or quote.get("confirmed_at") != sibling.get("direct_at")
                    ):
                        return []
                details["quote"] = quote
        else:
            return []
        seen.add(key)
        result.append({**entries[key], **details})
    return result


def ranking_candidate_row(
    candidate, projection: rank_prose.RankProseContext, *, fleet_catalogue=None
) -> dict[str, Any]:
    """Project storage evidence without constructing or copying discarded sheet branches."""
    if type(candidate) in (Candidate, _RankedCandidate):
        if RANKING_PROJECTION_PARAMETER in candidate.evidence:
            raise RankingDataRejected("A ranking projection cannot be used as fresh candidate evidence")
        values = {item.name: getattr(candidate, item.name) for item in fields(Candidate)}
        values["evidence"] = {
            key: value for key, value in candidate.evidence.items() if key in RANKING_PROJECTION_ROOTS
        }
        candidate = Candidate(**values)
    values = materialize_candidate(candidate, projection, display_facts=True).as_row()
    evidence = values.get("evidence")
    if type(evidence) is not dict or RANKING_PROJECTION_PARAMETER in evidence:
        raise RankingDataRejected("Fresh candidate evidence is unavailable for ranking projection")
    if isinstance(evidence.get("alternatives"), list):
        evidence = {**evidence, "alternatives": repo.pack_alternative_roles(evidence["alternatives"])}
    if fleet_catalogue is not None and "mining_ship_options" in evidence:
        evidence = {**evidence, "mining_ship_options": fleet_catalogue.pack(evidence["mining_ship_options"])}
    return {
        **values,
        "evidence": {
            **{key: value for key, value in evidence.items() if key in RANKING_PROJECTION_ROOTS},
            RANKING_PROJECTION_PARAMETER: RANKING_PROJECTION_VERSION,
        },
    }


def _candidate_text(value: Any) -> Any:
    """Retain an owned message at the native string-conversion point."""
    return value if prose.is_structured() and _rank_is_owned(value) else str(value)


def _joined(separator: Any, values: Iterable[Any]) -> Any:
    """Keep an empty native assembly empty before selecting its fallback."""
    if not prose.is_structured():
        return separator.join(values)
    copied = tuple(values)
    return prose.join(separator, copied) if copied else ""


def _rank_is_owned(value: Any) -> bool:
    """Only closed core nodes and the three native producer carriers are owned."""
    return prose.is_owned(value) or type(value) in (_RankReason, _InlineTerm, _OrLabels)


def _rank_native(value: Any, spec: str = "", conversion: int = -1) -> Any:
    """Give exact local carriers an explicit owned wrapper at their format point."""
    if type(value) in (_RankReason, _InlineTerm, _OrLabels):
        value = prose.owned(value)
    return prose.native(value, spec, conversion)


def _method_name(method: Any) -> Any:
    """Only the existing Emerit method labels are owned translatable leaves."""
    label = METHOD_LABELS.get(method, method)
    return prose.text(label) if type(method) is str and method in METHOD_LABELS else label


class _RankReason(Arg):
    """A producer-owned reason with local factual identity, never rendered identity."""

    __slots__ = ("message", "group_key")

    def __init__(self, message: Any, group_key: Any) -> None:
        self.message, self.group_key = message, group_key

    def render(self, lang: Lang, code: str) -> str:
        from emerit.msg import say

        return say(self.message, lang, code)


class _InlineTerm(Arg):
    """An inline client term whose original reader has already been called."""

    __slots__ = ("family", "key", "code")

    def __init__(self, family: str, key: str, code: str | None) -> None:
        self.family, self.key, self.code = family, key, code

    def render(self, lang: Lang, code: str) -> str:
        return terms.inline(self.family, self.key, self.code if self.code is not None else code)


def site_message(fact: Mapping[str, Any]) -> Any:
    """Project received site facts; names and ring labels remain opaque."""
    if fact.get("kind") == "missing":
        return Msg(N_("corps posable ?"))
    if fact.get("kind") == "body":
        short = fact.get("short") if fact.get("name") else Msg(N_("corps {0}"), fact.get("body_id"))
        klass = (
            Term("body_class", fact.get("body_class"), short=bool(fact.get("class_short")))
            if fact.get("body_class")
            else Msg(N_("classe inconnue"))
        )
        return Msg(N_("{0} ({1})"), short, klass)
    return fact.get("site")


def age_hours(now: datetime, stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        age = (now - parse_timestamp(stamp)).total_seconds() / 3600.0
        if (validity := ranking_refresh.observing.get()) is not None:
            validity.age(age)
        return age
    except ValueError:
        return None


def fmt_day(stamp: str | None, *, lang: Lang | None = None) -> str:
    """Show the day and month of an ISO reading in the requested language."""
    if not stamp:
        return "?"
    try:
        when = parse_timestamp(stamp)
        return lang.day_month(when) if lang is not None else when.strftime("%d/%m")
    except ValueError:
        return "?"


def is_belt(name: str | None) -> bool:
    """Asteroid belts around stars do not host resource extraction sites."""
    return bool(name) and name.strip().lower().endswith("belt")


Territory = list[tuple[str, float, float, float, str | None]]


# (SSP : population, niveau, état Powerplay au relevé ; BFP : distance à ta ligne de front, niveau)
PenaltyReadings = tuple[list[tuple[float | None, str, str | None]], list[tuple[float, str]]]


def _penalty_readings(
    conn: sqlite3.Connection,
    penalties: Mapping[int, Any] | None,
    territory: Territory,
    rules: GameRules,
) -> PenaltyReadings:
    """Group observed penalties by their predictors: state and population for SSP, frontier distance for BFP."""
    rows = penalties if penalties is not None else repo.all_system_penalties(conn)
    ssp: list[tuple[float | None, str, str | None]] = []
    bfp: list[tuple[float, str]] = []
    for address, row in rows.items():
        system = conn.execute(
            "SELECT x, y, z, population, powerplay_state FROM systems WHERE system_address = ?", (int(address),)
        ).fetchone()
        if system is None:
            continue
        if row["ssp"]:
            # l'état au moment du relevé : un système promu au tick suivant garde la SSP de son ancien rang
            seen = conn.execute(
                "SELECT powerplay_state FROM pp_observations WHERE system_address = ? AND observed_at <= ?"
                " AND powerplay_state IS NOT NULL ORDER BY observed_at DESC LIMIT 1",
                (int(address), row["observed_at"]),
            ).fetchone()
            state = seen[0] if seen is not None else system["powerplay_state"]
            population = float(system["population"]) if system["population"] is not None else None
            ssp.append((population, str(row["ssp"]), str(state) if state else None))
        if row["bfp"] and system["x"] is not None:
            front = nearest_own_system(
                territory,
                (float(system["x"]), float(system["y"]), float(system["z"])),
                rules.frontline_states,
            )
            if front is not None:
                bfp.append((front[0], str(row["bfp"])))
    return ssp, bfp


def _estimate_penalty(value: float | None, readings: Sequence[tuple[float, str]]) -> tuple[str, int] | None:
    """Niveau déduit de tes relevés, la pénalité croissant avec la valeur (distance à ta ligne de front).

    Quand tes relevés se rangent en bandes sans chevauchement (c'est le cas des tiens : Standard jusqu'à 46 AL,
    Moderate de 64 à 90, High de 103 à 131, Very High au-delà de 157 AL au 17 septembre 2026), chaque seuil tombe à
    mi-chemin entre deux bandes voisines et le niveau se calcule directement. Sinon, on retient le plus haut niveau
    relevé en dessous de `value`, borne prudente. Sous tous tes relevés, un système plus proche que ceux lus
    Standard l'est aussi (on ne descend pas sous Standard). Renvoie (niveau, nombre de relevés) ou None si aucun
    relevé ne borne cette valeur.
    """
    if value is None:
        return None
    usable = [(threshold, level) for threshold, level in readings if level in PENALTY_LEVELS]
    by_level: dict[str, list[float]] = {}
    for threshold, level in usable:
        by_level.setdefault(level, []).append(threshold)
    levels = sorted(by_level, key=PENALTY_LEVELS.index)
    bands = list(zip(levels, levels[1:], strict=False))
    if levels and all(max(by_level[low]) < min(by_level[high]) for low, high in bands):
        if value < min(by_level[levels[0]]) and levels[0] != PENALTY_LEVELS[0]:
            return None  # plus proche que tout relevé, et le plus bas n'est pas Standard : rien ne le borne
        chosen = levels[0]
        for low, high in bands:
            if value >= (max(by_level[low]) + min(by_level[high])) / 2.0:
                chosen = high
        return chosen, len(usable)
    below = [level for threshold, level in usable if threshold <= value]
    if below:
        return max(below, key=PENALTY_LEVELS.index), len(usable)
    above = [level for threshold, level in usable if threshold >= value]
    if above and min(above, key=PENALTY_LEVELS.index) == PENALTY_LEVELS[0]:
        return PENALTY_LEVELS[0], len(usable)
    return None


def _estimate_ssp(
    state: str | None, population: int | float | None, readings: Sequence[tuple[float | None, str, str | None]]
) -> tuple[str, int] | None:
    """Estimate the penalty level from observations in the same Powerplay state. Use the nearest population on a
    logarithmic scale and prefer the more severe level at a tie. Without population use the most frequent level
    for the state. Return the level and sample count, or None.
    """
    if not state:
        return None
    same = [(pop, level) for pop, level, seen in readings if seen == state and level in PENALTY_LEVELS]
    if not same:
        return None
    sized = [(pop, level) for pop, level in same if pop is not None and pop > 0]
    if population is not None and population > 0 and sized:
        target = math.log10(float(population))
        _gap, level = min(
            ((abs(math.log10(pop) - target), level) for pop, level in sized),
            key=lambda pair: (round(pair[0], 6), -PENALTY_LEVELS.index(pair[1])),
        )
        return level, len(same)
    counts: dict[str, int] = {}
    for _pop, level in same:
        counts[level] = counts.get(level, 0) + 1
    level = max(counts, key=lambda lv: (counts[lv], PENALTY_LEVELS.index(lv)))
    return level, len(same)


def nearest_own_system(
    territory: Territory,
    position: tuple[float, float, float],
    states: Sequence[str] | None = None,
) -> tuple[float, str, str | None] | None:
    """Système de ta puissance le plus proche (distance en AL, nom, état) ; None sans territoire.

    `states` borne la recherche aux états qui font ligne de front (Fortified, Stronghold d'après le wiki) :
    un système Exploited n'est pas un point d'appui, il ne compte pas pour la pénalité de profondeur.
    """
    best: tuple[float, str, str | None] | None = None
    for name, x, y, z, state in territory:
        if states is not None and state not in states:
            continue
        distance = math.dist(position, (x, y, z))
        if best is None or distance < best[0]:
            best = (distance, name, state)
    return None if best is None else (round(best[0], 1), best[1], best[2])


def fmt_population(value: int | None, *, lang: Lang | None = None) -> str:
    """Keep native thresholds and canonical words; localize decimals only when explicitly requested."""
    if value is None:
        return "?"
    if value >= 1_000_000_000:
        if lang is not None:
            return lang.decimal(value / 1_000_000_000, 1) + " G"
        return f"{value / 1_000_000_000:.1f} G".replace(".", ",")
    if value >= 1_000_000:
        if lang is not None:
            return lang.decimal(value / 1_000_000, 1) + " M"
        return f"{value / 1_000_000:.1f} M".replace(".", ",")
    if value >= 1_000:
        return f"{value / 1_000:.0f} k"
    return str(value)


def context_text(c: Mapping[str, Any], lang: str | None = None, *, ui_lang: Lang | None = None) -> str:
    """Contexte Powerplay d'un candidat (dictionnaire) : effet et bonus, front, population, pénalités ; ses termes du
    jeu dans ceux d'un client (`lang`, None : ceux de l'affichage, que le terminal pose aussi)."""
    if ui_lang is not None:
        return _context_ui(c, ui_lang, lang)
    parts: list[str] = []
    activity = c.get("pp_activity")
    bonus = float(c.get("bonus") or 0.0)
    if activity == "undermining":
        extras = [f"bonus +{bonus:.0%}"] if bonus else []
        vulnerability = float(c.get("vulnerability") or 1.0)
        if vulnerability != 1.0:
            extras.append(f"vulnérable à la vente de minerai ×{vulnerability:g}".replace(".", ","))
        parts.append(
            f"{effect_text(activity, lang)} contre {c.get('controlling_power') or '?'}"
            + (f" ({', '.join(extras)})" if extras else "")
        )
    elif activity == "reinforcement":
        # le minerai doit être extrait ET vendu ici pour payer des mérites de renforcement
        parts.append(f"{effect_text(activity, lang)} (extrait et vendu ici){f', bonus {bonus:+.0%}' if bonus else ''}")
    elif activity == "acquisition":
        # le minerai se vend ici mais s'extrait dans un appui de ta puissance (règle du jeu, mesurée le 02/10/2026)
        source = (c.get("evidence") or {}).get("acquisition_source") or {}
        where = f"minerai d'appui : {source['name']}" if source.get("name") else "minerai d'un appui, aucun chiffrable"
        parts.append(f"{effect_text(activity, lang)} ({where})")
    else:
        parts.append("effet Powerplay inconnu")
    if c.get("frontline_distance_ly") is not None:
        state = f", {terms.term('pp_state', c['frontline_state'], lang)}" if c.get("frontline_state") else ""
        parts.append(f"front à {float(c['frontline_distance_ly']):.0f} AL ({c.get('frontline_system') or '?'}{state})")
    else:
        parts.append("distance au front inconnue")
    parts.append(f"population {fmt_population(c.get('population'))}")
    bgs = c.get("faction_state")
    station_state = c.get("station_state")
    if bgs or station_state:
        states = [s for s in (c.get("faction_states") or []) if s]
        text = f"état BGS {state_label(bgs, lang)}"
        if len(states) > 1:
            text += f" ({states_label(states, lang)})"
        if station_state:
            text += f", station {state_label(station_state, lang)}"
        if c.get("economy"):
            family = "station_economy" if terms.canonical("station_economy", c["economy"]) is not None else "economy"
            text += f", économie {terms.term(family, c['economy'], lang)}"
        parts.append(text)
    if not penalties_apply(c):
        parts.append(f"pénalités de déstabilisation : sans objet ici ({effect_text(activity, lang)})")
    elif c.get("ssp") or c.get("bfp"):
        parts.append(
            f"pénalités de déstabilisation SSP {terms.term('penalty_level', c.get('ssp'), lang)}"
            f" / BFP {terms.term('penalty_level', c.get('bfp'), lang)}"
            + (f" (relevées le {fmt_day(c.get('penalties_observed_at'))})" if c.get("penalties_observed_at") else "")
        )
    elif c.get("stale_penalties"):
        parts.append(f"pénalités de déstabilisation : {stale_penalties_text(c['stale_penalties'], lang)}")
    else:
        parts.append("pénalités de déstabilisation non relevées")
    return " ; ".join(parts)


def _shared_display(value: Any, ui_lang: Lang, code: str | None) -> str:
    """Render exact producer-owned nodes; ordinary and foreign prose stays opaque."""
    if prose.is_owned(value):
        return prose.render(value, prose.RankProseContext(ui_lang, code if code is not None else terms.current()))
    return str(value)


def _context_ui(c: Mapping[str, Any], ui: Lang, code: str | None) -> str:
    """Project received Powerplay facts without changing the owner's branch decisions."""
    parts: list[str] = []
    activity = c.get("pp_activity")
    bonus = float(c.get("bonus") or 0.0)
    effect = effect_text(activity, code, ui_lang=ui)
    if activity == "undermining":
        extras = [ui.tr(N_("bonus {0}")).format(ui.pct(bonus, digits=0, signed=True))] if bonus else []
        vulnerability = float(c.get("vulnerability") or 1.0)
        if vulnerability != 1.0:
            multiplier = f"{vulnerability:g}"
            if ui.source:
                multiplier = multiplier.replace(".", ",")
            extras.append(ui.tr(N_("vulnérable à la vente de minerai ×{0}")).format(multiplier))
        text = ui.tr(N_("{0} contre {1}")).format(effect, c.get("controlling_power") or "?")
        if extras:
            text = ui.tr(N_("{0} ({1})")).format(text, ", ".join(extras))
        parts.append(text)
    elif activity == "reinforcement":
        text = ui.tr(N_("{0} (extrait et vendu ici)")).format(effect)
        if bonus:
            text += ui.tr(N_(", bonus {0}")).format(ui.pct(bonus, digits=0, signed=True))
        parts.append(text)
    elif activity == "acquisition":
        source = (c.get("evidence") or {}).get("acquisition_source") or {}
        where = (
            ui.tr(N_("minerai d'appui : {0}")).format(source["name"])
            if source.get("name")
            else ui.tr(N_("minerai d'un appui, aucun chiffrable"))
        )
        parts.append(ui.tr(N_("{0} ({1})")).format(effect, where))
    else:
        parts.append(ui.tr(N_("effet Powerplay inconnu")))
    if c.get("frontline_distance_ly") is not None:
        state = (
            ui.tr(N_(", {0}")).format(terms.term("pp_state", c["frontline_state"], code))
            if c.get("frontline_state")
            else ""
        )
        parts.append(
            ui.tr(N_("front à {0} AL ({1}{2})")).format(
                f"{float(c['frontline_distance_ly']):.0f}", c.get("frontline_system") or "?", state
            )
        )
    else:
        parts.append(ui.tr(N_("distance au front inconnue")))
    parts.append(ui.tr(N_("population {0}")).format(fmt_population(c.get("population"), lang=ui)))
    bgs, station_state = c.get("faction_state"), c.get("station_state")
    if bgs or station_state:
        states = [s for s in (c.get("faction_states") or []) if s]
        text = ui.tr(N_("état BGS {0}")).format(state_label(bgs, code, ui_lang=ui))
        if len(states) > 1:
            text += ui.tr(N_(" ({0})")).format(states_label(states, code, ui_lang=ui))
        if station_state:
            text += ui.tr(N_(", station {0}")).format(state_label(station_state, code, ui_lang=ui))
        if c.get("economy"):
            family = "station_economy" if terms.canonical("station_economy", c["economy"]) is not None else "economy"
            text += ui.tr(N_(", économie {0}")).format(terms.term(family, c["economy"], code))
        parts.append(text)
    penalty_effect = terms.inline("effect", "undermining", code)
    if not penalties_apply(c):
        parts.append(ui.tr(N_("pénalités de {0} : sans objet ici ({1})")).format(penalty_effect, effect))
    elif c.get("ssp") or c.get("bfp"):
        text = ui.tr(N_("pénalités de {0} SSP {1} / BFP {2}")).format(
            penalty_effect,
            terms.term("penalty_level", c.get("ssp"), code),
            terms.term("penalty_level", c.get("bfp"), code),
        )
        if c.get("penalties_observed_at"):
            text += ui.tr(N_(" (relevées le {0})")).format(fmt_day(c.get("penalties_observed_at"), lang=ui))
        parts.append(text)
    elif c.get("stale_penalties"):
        parts.append(
            ui.tr(N_("pénalités de {0} : {1}")).format(
                penalty_effect, stale_penalties_text(c["stale_penalties"], code, ui_lang=ui)
            )
        )
    else:
        parts.append(ui.tr(N_("pénalités de {0} non relevées")).format(penalty_effect))
    return ui.tr(N_(" ; ")).join(parts)


def _rate_reference_ui(c: Mapping[str, Any], ui: Lang, code: str | None) -> str | None:
    """Use received reference keys, never the legacy prose suffix recognizer."""
    best = c.get("system_factor_max")
    if best is None:
        return None
    label = _shared_display(c.get("system_factor_max_label") or "?", ui, code)
    facts = (c.get("evidence") or {}).get("rate_reference")
    if type(facts) is dict:
        targets, ssp, bfp = facts.get("targets"), facts.get("ssp"), facts.get("bfp")
        if (
            type(targets) in (list, tuple)
            and all(type(name) is str and name.strip() for name in targets)
            and type(ssp) is str
            and ssp in PENALTY_LEVELS
            and type(bfp) is str
            and bfp in PENALTY_LEVELS
        ):
            target = ", ".join(targets) if targets else ui.tr(N_("puissance non vulnérable"))
            label = ui.tr(N_("{0} en SSP {1} et BFP {2}")).format(
                target, terms.term("penalty_level", ssp, code), terms.term("penalty_level", bfp, code)
            )
    text = ui.tr(N_("au mieux {0} : {1}")).format("×" + ui.decimal(float(best), 2), label)
    focused = c.get("system_factor_max_focused")
    if focused is not None and float(focused) > float(best):
        text += ui.tr(N_(" ({0} dans la ⌖ cible Powerplay de ta puissance)")).format(
            "×" + ui.decimal(float(focused), 2)
        )
    return text


def stale_penalties_text(
    stale: Mapping[str, Any],
    lang: str | None = None,
    *,
    mark: Callable[[str, Any, str | None], str] | None = None,
    ui_lang: Lang | None = None,
) -> str:
    """« relevé du 16/09 (SSP standard / BFP très élevée), quand le système était Exploité : à refaire » : ton
    relevé de pénalités fait dans un état Powerplay que le système a quitté (`Candidate.stale_penalties`). Ses termes
    dans ceux d'un client (`lang`, None : ceux de l'affichage) ; `mark` les écrit (`sheet.marked_term` pour une
    fiche, `terms.term` sinon)."""
    word = mark or terms.term
    state = str(stale.get("state") or "")
    if ui_lang is not None:
        return ui_lang.tr(N_("relevé du {0} (SSP {1} / BFP {2}), quand le système était {3} : à refaire")).format(
            fmt_day(stale.get("observed_at"), lang=ui_lang),
            word("penalty_level", stale.get("ssp"), lang),
            word("penalty_level", stale.get("bfp"), lang),
            word("pp_state", state, lang),
        )
    return (
        f"relevé du {fmt_day(stale.get('observed_at'))} (SSP {word('penalty_level', stale.get('ssp'), lang)}"
        f" / BFP {word('penalty_level', stale.get('bfp'), lang)}), quand le système était"
        f" {word('pp_state', state, lang)} : à refaire"
    )


def penalties_apply(c: Mapping[str, Any]) -> bool:
    """Les pénalités SSP et BFP pèsent-elles dans ce système ? Ce que l'évaluation a décidé (`Candidate`) ; une
    ligne d'avant ce champ garde l'ancienne lecture, où elles pesaient partout."""
    value = c.get("penalties_apply")
    return True if value is None else bool(value)


def _times(value: float) -> str:
    return f"×{value:.2f}".replace(".", ",")


# le libellé du multiplicateur de référence tel que `score.max_system_factor` le range : « <puissances> en SSP et BFP
# Standard », ou « puissance non vulnérable en … » quand aucune ne l'est ; l'affichage en réécrit le niveau
RATE_LABEL_TAIL = " en SSP et BFP Standard"


def rate_reference_text(c: Mapping[str, Any], lang: str | None = None, *, ui_lang: Lang | None = None) -> str | None:
    """« au mieux ×1,50 : Zemina Torval en SSP et BFP standard (×1,83 dans la ⌖ cible Powerplay de ta puissance) » :
    le taux de référence, rapporté à la loi du niveau sans pénalité ; le niveau dans les termes d'un client (`lang`,
    None : ceux de l'affichage)."""
    if ui_lang is not None:
        return _rate_reference_ui(c, ui_lang, lang)
    best = c.get("system_factor_max")
    if best is None:
        return None
    label = str(c.get("system_factor_max_label") or "?")
    if label.endswith(RATE_LABEL_TAIL):
        label = label[: -len(RATE_LABEL_TAIL)] + f" en SSP et BFP {terms.term('penalty_level', 'standard', lang)}"
    text = f"au mieux {_times(float(best))} : {label}"
    focused = c.get("system_factor_max_focused")
    if focused is not None and float(focused) > float(best):
        text += f" ({_times(float(focused))} dans la ⌖ cible Powerplay de ta puissance)"
    return text


def rate_fact_text(c: Mapping[str, Any], lang: str | None = None, *, ui_lang: Lang | None = None) -> str | None:
    """Taux de ce système, d'où il vient, et le taux de référence : « ×0,67 (mesuré) ; au mieux ×1,50 : … »."""
    value = c.get("system_factor")
    if value is None:
        return None
    parts = [
        f"{_times(float(value))} ici ({'estimé' if c.get('system_factor_estimated') else 'mesuré'})"
        if ui_lang is None
        else ui_lang.tr(N_("{0} ici ({1})")).format(
            "×" + f"{float(value):.2f}".replace(".", "," if ui_lang.source else "."),
            ui_lang.tr(N_("estimé")) if c.get("system_factor_estimated") else ui_lang.tr(N_("mesuré")),
        )
    ]
    share = float(value) / float(c["system_factor_max"]) if c.get("system_factor_max") else None
    reference = rate_reference_text(c, lang) if ui_lang is None else rate_reference_text(c, lang, ui_lang=ui_lang)
    if reference:
        parts.append(
            reference
            + (
                (
                    f", soit {share:.0%} du mieux possible"
                    if ui_lang is None
                    else ui_lang.tr(N_(", soit {0} du mieux possible")).format(ui_lang.pct(share, digits=0))
                )
                if share is not None
                else ""
            )
        )
    return " ; ".join(parts) if ui_lang is None else ui_lang.tr(N_(" ; ")).join(parts)


def body_short(name: str | None, system_name: str | None) -> str | None:
    """Remove the system name from a body name, retaining its local designation."""
    if not name:
        return None
    text = name.strip()
    prefix = (system_name or "").strip()
    if prefix and text.lower().startswith(prefix.lower() + " "):
        text = text[len(prefix) + 1 :]
    return text or name.strip()


def _body_labels(classes: list[str]) -> str:
    return _joined(", ", (body_class_text(c, short=True) for c in classes))


def _labels(classes: list[str]) -> str:
    return _joined(",", (ring_class_text(c, short=True) for c in classes)) or "?"


def _exclude(candidate: Candidate, reason: str, *, first: bool = False) -> None:
    """Exclude a system and store its first exclusion reason separately so the destination summary and sheet can
    display it directly.
    """
    candidate.status = "exclu"
    candidate.add_reason(
        reason, kind="additional_exclusion" if "exclusion" in candidate.evidence else "exclusion", first=first
    )
    candidate.evidence.setdefault("exclusion", reason)


def exclusion_reason(c: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """Pourquoi ce système est exclu (la première cause relevée par l'évaluation) ; None s'il ne l'est pas."""
    if c.get("status") != "exclu":
        return None
    if lang is not None and terms_code is not None:
        # Freeze native selection before rendering, including a first reason whose canonical text is empty.
        reasons_with_native = [(reason, str(reason)) for reason in c.get("reasons") or []]
        selected = (c.get("evidence") or {}).get("exclusion")
        if selected:
            native = None
        elif reasons_with_native:
            selected, native = reasons_with_native[0]
        else:
            return lang.tr("raison non précisée")
        return (
            prose.render(selected, prose.RankProseContext(lang, terms_code))
            if prose.is_owned(selected)
            else str(selected)
            if native is None
            else native
        )
    reasons = [str(r) for r in c.get("reasons") or []]
    return str(
        (c.get("evidence") or {}).get("exclusion")
        or (reasons[0] if reasons else lang.tr("raison non précisée") if lang is not None else "raison non précisée")
    )


def fitting_rings(option: Mapping[str, Any], ring_details: list[dict[str, Any]], rules: GameRules) -> list[str]:
    """Anneaux du système où la méthode de l'option atteint sa marchandise, quand ils ne sont qu'une partie des
    anneaux : sans hotspot ni mesure, ce sont eux qu'il faut viser. Vide quand tous conviennent, quand aucun ne
    convient ou quand une classe inconnue empêche de trancher."""
    rings = [d for d in ring_details if d.get("kind") == "ring"]
    if not rings or any(not d.get("class") for d in rings):
        return []
    reach = rules.asteroid.get(str(option.get("commodity")), {})
    fit = [str(d.get("ring")) for d in rings if option.get("method") in reach.get(str(d["class"]), ())]
    return fit if len(fit) < len(rings) else []


def _or_list(names: list[str], limit: int = 3) -> str:
    """« A », « A ou B », « A, B ou C » ; au-delà de `limit`, les premiers puis « … »."""
    if len(names) > limit:
        return prose.add(_joined(", ", names[:limit]), " …")
    if len(names) > 1:
        return prose.add(prose.add(_joined(", ", names[:-1]), prose.text(N_(" ou "))), names[-1])
    return names[0] if names else ""


def _incompatible_reason(
    commodity: str,
    method: str,
    rings_ok: Sequence[str],
    site_rings: list[dict[str, Any]],
    fallback_classes: Sequence[str],
    methods: frozenset[str],
    rules: GameRules,
) -> str:
    """Explain which requested mining method or ring requirement excludes this observation."""
    present = [s["class"] for s in site_rings if s.get("class")] if site_rings else list(fallback_classes)
    where = prose.text(N_("anneau du site")) if site_rings else prose.text(N_("anneaux"))
    method_arg = _rank_native(_method_name(method), "")
    wanted = sorted(rings_ok)
    text = prose.text(
        N_("{0} : il faut {1}, {2} {3}"),
        method_arg,
        _rank_native(_labels(wanted), ""),
        _rank_native(where, ""),
        _rank_native(_labels(present), ""),
    )
    alternative = None
    # ce qui marcherait ici avec une autre méthode de minage, dans l'ordre d'accessibilité de la table
    table = rules.asteroid.get(commodity) or {}
    for other in ASTEROID_METHODS:
        if other in methods:
            continue
        klass = next((c for c in present if other in (table.get(c) or ())), None)
        if klass is not None:
            alternative = (other, klass)
            label = _method_name(other)
            if prose.is_structured():
                text = prose.add(
                    text,
                    prose.text(
                        N_(" ; {0} possible sur {1}, méthode non activée"),
                        _rank_native(label, ""),
                        _rank_native(_labels([klass]), ""),
                    ),
                )
            else:
                text += prose.text(
                    N_(" ; {0} possible sur {1}, méthode non activée"),
                    _rank_native(label, ""),
                    _rank_native(_labels([klass]), ""),
                )
            break
    if (
        prose.is_structured()
        and type(method) is str
        and type(site_rings) is list
        and all(type(key) is str for key in (*wanted, *present))
    ):
        return _RankReason(text, ("I", method, tuple(wanted), bool(site_rings), tuple(present), alternative))
    if prose.is_structured():
        return prose.render(text, prose.canonical(terms.current()))
    return text


def _calculation_contexts(snapshot: ship_role_reader.Snapshot) -> dict[str, ship_roles.RoleEvaluationContext]:
    return {
        name: context
        for name in ("ring_mining", "planetary_mining", "power_transport", "flood")
        if (context := snapshot.context(name)) is not None
    }


def _fleet_contexts(snapshot: ship_role_reader.Snapshot) -> tuple[ship_roles.RoleEvaluationContext, ...]:
    return (*snapshot.fleet_mining, *snapshot.fleet_planetary)


def _comparison_contexts(snapshot: ship_role_reader.Snapshot) -> tuple[ship_roles.RoleEvaluationContext, ...]:
    fleet = _fleet_contexts(snapshot)
    if not fleet and not {"ring_mining", "planetary_mining"}.intersection(snapshot.fleet_assignments):
        return ()
    present = set(snapshot.fleet_assignments) | {context.assignment for context in fleet}
    explicit = tuple(
        context
        for name in ("ring_mining", "planetary_mining")
        if name not in present and (context := snapshot.context(name)) is not None and context.role.mode != "automatic"
    )
    return fleet + explicit


def ranking_role_fingerprint(snapshot: ship_role_reader.Snapshot) -> str | None:
    """Bind the assignments and competing outfits used by this ranking."""
    contexts = _calculation_contexts(snapshot)
    fleet = (*_fleet_contexts(snapshot), *snapshot.fleet_cargo)
    if not contexts and not fleet and not snapshot.fleet_assignments:
        return None
    compared_cargo = {"power_transport", "flood"}.intersection(snapshot.fleet_assignments)
    payload = [(name, context.fingerprint) for name, context in sorted(contexts.items()) if name not in compared_cargo]
    role_assignments = dict(snapshot.document.assignments)
    payload.extend(("cargo_assignment", name, role_assignments.get(name)) for name in sorted(compared_cargo))
    payload.extend(("fleet", assignment) for assignment in sorted(snapshot.fleet_assignments))
    payload.extend(sorted((context.assignment, context.fingerprint) for context in fleet))
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def _context_methods(context: ship_roles.RoleEvaluationContext, rules: GameRules) -> frozenset[str]:
    permitted = ship_role_reader.effective_methods(context, rules) or frozenset()
    return permitted & ({"planetary"} if context.assignment == "planetary_mining" else set(ASTEROID_METHODS))


def _calculation_methods(
    contexts: Mapping[str, ship_roles.RoleEvaluationContext],
    rules: GameRules,
    allowed: frozenset[str] | None = None,
    *,
    fleet: Sequence[ship_roles.RoleEvaluationContext] = (),
    fleet_assignments: Sequence[str] = (),
) -> frozenset[str]:
    competing = set(fleet_assignments) | {ctx.assignment for ctx in fleet}
    effective = [*fleet, *(ctx for key, ctx in contexts.items() if key not in competing)]
    result = frozenset().union(
        *(_context_methods(ctx, rules) for ctx in effective if ctx.assignment in ("ring_mining", "planetary_mining"))
    )
    return result if allowed is None else result & allowed


def _calculation_pads(contexts, fleet=(), fleet_assignments=()) -> frozenset[str]:
    competing = set(fleet_assignments) | {ctx.assignment for ctx in fleet}
    options = [*fleet, *(ctx for key, ctx in contexts.items() if key not in competing)]
    return frozenset(pad for context in options if (pad := context.role.field("pad").value) in PAD_RANK)


def ranking_mining_methods(snapshot, contexts, rules, allowed, fallback, fleet):
    """Cargo assignments never suppress mining methods inherited from the player's settings."""
    if not fleet and not {"ring_mining", "planetary_mining"}.intersection((*contexts, *snapshot.fleet_assignments)):
        return frozenset(allowed) if allowed else fallback
    return _calculation_methods(contexts, rules, allowed, fleet=fleet, fleet_assignments=snapshot.fleet_assignments)


def _laser_market_requirements(conn, snapshot, rules, settings, methods) -> dict[str, int]:
    """Minimum demand per ship pad among outfits capable of a laser sale."""
    if "laser" not in methods:
        return {}
    contexts = _comparison_contexts(snapshot) if snapshot is not None else ()
    if not contexts and (snapshot is None or "ring_mining" not in snapshot.fleet_assignments):
        context = snapshot.context("ring_mining") if snapshot is not None else None
        if context is None:
            if snapshot is not None and snapshot.document.status != "absent":
                return {}
            floor = (
                _demand_floor(settings.min_demand, repo.mining_capacity(conn)[0])
                if rules.state_prices.demand_limits_sale
                else 0
            )
            return {settings.required_pad: floor}
        contexts = (context,)
    required = {}
    for ctx in contexts:
        pad = ctx.role.field("pad").value
        capacity = ship_role_reader.effective_capacity(ctx)
        if (
            ctx.assignment == "ring_mining"
            and not ctx.role.reasons
            and pad in PAD_RANK
            and capacity
            and capacity > 0
            and "laser" in _context_methods(ctx, rules)
        ):
            floor = _demand_floor(settings.min_demand, capacity) if rules.state_prices.demand_limits_sale else 0
            required[pad] = min(required.get(pad, floor), floor)
    return required


def _role_metadata(context: ship_roles.RoleEvaluationContext) -> dict[str, Any]:
    return {
        "role": context.role.role,
        "mode": context.role.mode,
        "assignment": context.assignment,
        "fingerprint": context.fingerprint,
        "legacy": context.role.legacy,
        "capacity_field": context.capacity_field(),
        "ship_key": context.role.ship_key,
        "reference": asdict(context.role.reference) if context.role.reference is not None else None,
        "fields": {name: asdict(value) for name, value in context.role.fields},
        "reasons": list(context.role.reasons),
    }


@dataclass(frozen=True, slots=True)
class _MarketRole:
    context: ship_roles.RoleEvaluationContext
    pads: frozenset[str]
    methods: frozenset[str]
    capacity: int | None
    metadata: dict[str, Any]


def _market_role(
    context: ship_roles.RoleEvaluationContext | None, rules: GameRules, cache: dict[int, _MarketRole] | None
) -> _MarketRole | None:
    if context is None:
        return None
    cached = cache.get(id(context)) if cache is not None else None
    if cached is not None and cached.context is context:
        return cached
    minimum = PAD_RANK.get(ship_role_reader.effective_pad(context))
    pads = frozenset(pad for pad, rank in PAD_RANK.items() if minimum is not None and rank >= minimum)
    capacity = ship_role_reader.effective_capacity(context)
    methods = ship_role_reader.effective_methods(context, rules) or frozenset()
    if (
        capacity is None
        or capacity <= 0
        or context.role.reasons
        or (
            context.assignment == "planetary_mining"
            and not context.role.legacy
            and context.role.field("vehicle").value not in rules.rhino.vehicles
        )
    ):
        methods = frozenset()
    role = _MarketRole(context, pads, methods, capacity, _role_metadata(context))
    if cache is not None:
        cache[id(context)] = role
    return role


def _role_option(
    option: dict[str, Any],
    station: Mapping[str, Any],
    context: ship_roles.RoleEvaluationContext | None,
    rules: GameRules,
    metadata_cache: dict[int, _MarketRole] | None = None,
) -> None:
    role = _market_role(context, rules, metadata_cache)
    if role is None:
        return
    admitted = station["max_pad"] in role.pads and option.get("method") in role.methods
    option.update(role_context=role.metadata, capacity=role.capacity, role_admitted=admitted)
    option["usable"] = bool(option["usable"] and admitted)


def _detach_option_roles(options: Sequence[dict[str, Any]]) -> None:
    """Keep temporary shared role metadata private to one calculation."""
    for option in options:
        if isinstance(option.get("role_context"), dict):
            option["role_context"] = deepcopy(option["role_context"])


# Both discovery queries and the detailed station read join a single table carrying landing-pad information.
_STATION_PAD_SQL = (
    "COALESCE(max_pad, CASE WHEN json_valid(landing_pads) AND json_extract(landing_pads, '$.Large') > 0 THEN 'L'"
    " WHEN json_valid(landing_pads) AND json_extract(landing_pads, '$.Medium') > 0 THEN 'M'"
    " WHEN json_valid(landing_pads) AND json_extract(landing_pads, '$.Small') > 0 THEN 'S' END)"
)

# Commodity receipts can identify a carrier before a station sighting includes its type.
_FIXED_STATION_SQL = (
    "st.is_carrier = 0 AND st.is_stronghold_carrier = 0 AND NOT EXISTS"
    " (SELECT 1 FROM markets port WHERE port.market_id = st.market_id AND port.is_carrier = 1)"
)


def requires_fleet(activities: Iterable[str]) -> bool:
    """Only mining and cargo rotations use ship assignments to rank destinations."""
    return not {MINING_ACTIVITY, power_loops.TRANSPORT, power_loops.FLOOD}.isdisjoint(activities)


def _activity_destinations(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    activities: frozenset[str],
) -> dict[int, str]:
    """Find non-mining targets by the same territorial and location rules as their scores.

    Start from known Powerplay systems. Neither a mineral buyer nor a pad is a
    prerequisite for a scan or a kill. Consult station types only for targets
    not already admitted by the population or a hunting ground.
    """
    selected = {
        key: rules.activities[key]
        for key in activities.intersection(SCOREABLE_ACTIVITIES) - {MINING_ACTIVITY}
        if key in rules.activities
    }
    if not selected:
        return {}
    grounds = set()
    hunts = set()
    if selected.keys() & {"bounty_hunting", "commit_crimes", "scan_ships_wakes"}:
        grounds.update(
            row[0]
            for row in conn.execute(
                "SELECT system_address FROM signal_sightings WHERE signal_class LIKE 'res%'"
                " OR signal_class IN ('nav_beacon','compromised_nav_beacon')"
                " UNION ALL SELECT system_address FROM site_catalog WHERE res_level IS NOT NULL"
                " UNION ALL SELECT system_address FROM res_notes WHERE res_class != 'none'"
                " UNION ALL SELECT system_address FROM bounties WHERE site IN ('nav_beacon','compromised_nav_beacon')"
                " UNION ALL SELECT system_address FROM system_visits WHERE res_drops > 0"
            )
        )
    if "bounty_hunting" in selected:
        hunts.update(row[0] for row in conn.execute("SELECT DISTINCT system_address FROM bounties"))

    @cache
    def paying(effect, power):
        return {key for key, activity in selected.items() if activity.pays(effect, power)}

    result = {}
    for address, name, population, owner, state, powers, conflict in conn.execute(
        "SELECT system_address,name,population,controlling_power,powerplay_state,powers,conflict_progress"
        " FROM systems WHERE powerplay_state IS NOT NULL"
    ):
        effect = activity_for(
            owner,
            state,
            settings.power,
            rules.hostile_states,
            stored_powers(powers, conflict) if state == "Unoccupied" else None,
        )
        permitted = paying(effect, owner)
        if not permitted:
            continue
        if (
            (population and "power_kills" in permitted)
            or (
                (population or address in grounds)
                and permitted & {"commit_crimes", "scan_ships_wakes", "bounty_hunting"}
            )
            or (address in hunts and "bounty_hunting" in permitted)
        ):
            result[address] = name
            continue
        cargo = not permitted.isdisjoint((power_loops.TRANSPORT, power_loops.FLOOD))
        if cargo or permitted & {"holoscreen_hacking", "scan_datalinks"}:
            for station_type, carrier, stronghold in conn.execute(
                "SELECT station_type,is_carrier,is_stronghold_carrier FROM stations WHERE system_address=?",
                (address,),
            ):
                if (
                    (cargo and not carrier and not stronghold)
                    or ("holoscreen_hacking" in permitted and not carrier and is_orbital_port(station_type))
                    or ("scan_datalinks" in permitted and is_megaship(station_type))
                ):
                    result[address] = name
                    break
    return result


def _universe(
    conn: sqlite3.Connection,
    methods: frozenset[str] = frozenset(),
    settings: Settings | None = None,
    rules: GameRules | None = None,
    required_pads: frozenset[str] | None = None,
    *,
    laser_requirements: Mapping[str, int] | None = None,
    selection: market_selection.Snapshot | None = None,
    commodities: frozenset[str] | None = None,
    now: datetime | None = None,
) -> dict[int, str | None]:
    """Discover destinations from a mining site, a recorded surface deposit or an eligible ore buyer.

    Laser offers require a compatible ring locally or in acquisition support range. Other asteroid methods
    can match an observed hotspot. Surface sites need a hostile undermining system and a dock that fits.
    """
    systems: dict[int, str | None] = {}
    if "planetary" in methods:
        # A personal deposit or harvest can identify a body before its FSS signal.
        # Read the sparse observation tables once, before joining eligible systems.
        sample_filter, sample_params = repo.ground_evidence_filter(conn, sessions=False)
        session_filter, session_params = repo.ground_evidence_filter(conn, sessions=True)
        mixed_ore = ""
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 82:
            mixed_ore = (
                " OR EXISTS (SELECT 1 FROM json_each("
                "CASE WHEN json_valid(mineral_tonnes) THEN mineral_tonnes END)"
                " WHERE type='integer' AND value>0)"
            )
        observed_sites = f"""
            WITH sites(system_address, body_name) AS (
                SELECT system_address, body_name FROM ground_samples
                 WHERE reason = 'harvest' AND tonnes > 0 AND (commodity != ''{mixed_ore}) AND {sample_filter}
                UNION SELECT system_address, body_name FROM ground_deposits WHERE commodity != ''
                UNION SELECT g.system_address, g.body_name FROM ground_spots g,
                    json_each(CASE WHEN json_valid(g.deposits) THEN g.deposits ELSE '[]' END) d
                 WHERE d.type = 'object' AND json_extract(d.value, '$.commodity') != ''
                UNION SELECT system_address, body_name FROM mining_sessions,
                    json_each(CASE WHEN json_valid(refined) THEN refined ELSE '{{}}' END) r
                 WHERE vehicle IS NOT NULL AND tons > 0 AND r.value > 0 AND {session_filter}
            )
            SELECT DISTINCT sites.system_address, s.name FROM sites
            JOIN systems s ON s.system_address = sites.system_address
            WHERE trim(sites.body_name) != '' AND trim(sites.body_name) != s.name COLLATE NOCASE
        """
        site_params = ()
        if settings is not None and rules is not None:
            hostile = tuple(rules.hostile_states)
            requirements = required_pads if required_pads is not None else {settings.required_pad}
            pads = [pad for pad, rank in PAD_RANK.items() if any(rank >= PAD_RANK[need] for need in requirements)]
            sql = (
                "SELECT DISTINCT b.system_address, b.star_system FROM bodies b"
                " JOIN systems s ON s.system_address = b.system_address"
                " WHERE b.mining_locations > 0 AND s.controlling_power IS NOT NULL AND s.controlling_power != ?"
                f" AND s.powerplay_state IN ({', '.join('?' * len(hostile))})"
                " AND EXISTS (SELECT 1 FROM stations st WHERE st.system_address = b.system_address"
                f" AND {_FIXED_STATION_SQL} AND {_STATION_PAD_SQL} IN ({', '.join('?' * len(pads))}))"
            )
            rows = conn.execute(sql, (settings.power, *hostile, *pads))
            observed_sites += (
                " AND s.controlling_power IS NOT NULL AND s.controlling_power != ?"
                f" AND s.powerplay_state IN ({', '.join('?' * len(hostile))})"
                " AND EXISTS (SELECT 1 FROM stations st WHERE st.system_address = sites.system_address"
                f" AND {_FIXED_STATION_SQL} AND {_STATION_PAD_SQL} IN ({', '.join('?' * len(pads))}))"
            )
            site_params = (settings.power, *hostile, *pads)
        else:
            rows = conn.execute("SELECT DISTINCT system_address, star_system FROM bodies WHERE mining_locations > 0")
        for row in rows:
            systems.setdefault(int(row[0]), row[1])
        for row in conn.execute(observed_sites, (*sample_params, *session_params, *site_params)):
            systems.setdefault(int(row[0]), row[1])
    for row in conn.execute(
        "SELECT DISTINCT system_address, star_system FROM signal_sightings WHERE signal_class LIKE 'res%'"
    ):
        systems.setdefault(int(row[0]), row[1])
    for row in conn.execute(
        "SELECT DISTINCT system_address, system_name FROM site_catalog WHERE system_address IS NOT NULL"
    ):
        systems.setdefault(int(row[0]), row[1])
    other_methods = methods & (set(ASTEROID_METHODS) - {"laser"})
    if settings is not None and rules is not None:
        selection = selection if selection is not None else market_selection.load(conn)
    if other_methods and settings is not None and rules is not None:
        hostile = tuple(rules.hostile_states)
        requirements = required_pads if required_pads is not None else {settings.required_pad}
        pads = [pad for pad, rank in PAD_RANK.items() if any(rank >= PAD_RANK[need] for need in requirements)]
        entries = rules.entries(other_methods)
        sql = (
            "SELECT DISTINCT r.system_address, s.name, r.body_name, j.key, st.market_id FROM ring_signals r"
            " JOIN systems s ON s.system_address = r.system_address"
            " CROSS JOIN json_each(CASE WHEN json_valid(r.signals) THEN r.signals ELSE '{}' END) j"
            " CROSS JOIN stations st ON st.system_address = r.system_address"
            " JOIN market_observations m ON m.market_id = st.market_id AND m.commodity = j.key"
            " WHERE j.type = 'integer' AND j.value > 0 AND s.controlling_power IS NOT NULL AND s.controlling_power != ?"
            f" AND s.powerplay_state IN ({', '.join('?' * len(hostile))})"
            f" AND {_FIXED_STATION_SQL}"
            f" AND {_STATION_PAD_SQL} IN ({', '.join('?' * len(pads))}) AND m.is_latest = 1 AND m.sell_price > 0"
            f" AND (st.status IS NULL OR st.status NOT IN ({', '.join('?' * len(DAMAGED_STATION_STATES))}))"
        )
        for address, name, body, ore, market in conn.execute(
            sql, (settings.power, *hostile, *pads, *DAMAGED_STATION_STATES)
        ):
            if address in systems or ore not in entries or market in selection.excluded(address):
                continue
            if commodities is not None and ore not in commodities:
                continue
            _, rings = _rings(conn, address, name)
            key = ring_key(body, name)
            if not key:
                continue
            if is_ring(body):
                matching = [r for r in rings if r["key"] == key]
                if not matching:
                    systems[address] = name
            else:
                matching = [r for r in rings if r["key"] and ring_key(r["body"], name) == key]
            if any(not r["class"] or r["class"] in entries[ore][0] for r in matching):
                systems[address] = name
    if settings is not None and rules is not None and "laser" in methods:
        _discover_laser_sites(
            conn,
            systems,
            settings,
            rules,
            laser_requirements
            if laser_requirements is not None
            else _laser_market_requirements(conn, None, rules, settings, methods),
            selection,
            commodities,
            now,
        )
    return systems


def _laser_dock_floors(requirements):
    floors = {}
    for pad, size in PAD_RANK.items():
        admitted = [floor for need, floor in requirements.items() if size >= PAD_RANK[need]]
        if admitted:
            floors[pad] = min(admitted)
    return floors


def _laser_buyer_query(floors, goods, *, minimums=None, dated=False):
    pads = tuple(floors)
    columns = "SELECT s.system_address, s.name, st.market_id, m.commodity, m.sell_price"
    if dated:
        columns += ", max(m.observed_at, m.last_confirmed_at)"
    if minimums and min(minimums.values()) >= HIGH_BID_INDEX_FLOOR:
        values = ", ".join("(?,?)" for _ in minimums)
        sql = (
            f"WITH wanted(commodity, minimum) AS (VALUES {values}) {columns} FROM wanted"
            " CROSS JOIN market_observations m ON m.commodity = wanted.commodity AND m.sell_price >= wanted.minimum"
            " CROSS JOIN stations st ON st.market_id = m.market_id"
            " CROSS JOIN systems s ON s.system_address = st.system_address"
            f" WHERE m.is_latest = 1 AND m.sell_price >= {HIGH_BID_INDEX_FLOOR}"
        )
        params = tuple(value for item in minimums.items() for value in item)
    else:
        sql = (
            f"{columns} FROM systems s CROSS JOIN stations st ON st.system_address = s.system_address"
            " CROSS JOIN market_observations m ON m.market_id = st.market_id"
            " WHERE m.is_latest = 1 AND m.sell_price > 0 AND m.commodity IN (" + ",".join("?" for _ in goods) + ")"
        )
        params = tuple(goods)
    sql += (
        f" AND {_FIXED_STATION_SQL}"
        f" AND {_STATION_PAD_SQL} IN (" + ",".join("?" for _ in pads) + ")"
        " AND (st.status IS NULL OR st.status NOT IN (" + ",".join("?" for _ in DAMAGED_STATION_STATES) + "))"
    )
    params += (*pads, *DAMAGED_STATION_STATES)
    if any(floors.values()):
        sql += (
            f" AND COALESCE(m.demand, 0) >= CASE {_STATION_PAD_SQL} "
            + " ".join("WHEN (?) THEN (?)" for _ in pads)
            + " END"
        )
        for pad, floor in floors.items():
            params += (pad, floor)
    return sql, params


def _orders_below_effective_demand(conn, floors, goods, now, refill_minutes):
    """Check only buy orders affected by recent sales, using the same demand as the sheet."""
    if not any(floors.values()):
        return set()
    age = timedelta(hours=OWN_SALES_HOURS)
    if refill_minutes > 0:
        age = timedelta(minutes=min(OWN_SALES_HOURS * 60, refill_minutes))
    recent = conn.execute(
        "SELECT s.market_id,s.commodity,s.sold_at,s.tons,m.observed_at,m.last_confirmed_at,m.demand,"
        f" {_STATION_PAD_SQL} AS pad FROM sales s"
        " CROSS JOIN market_observations m ON m.market_id=s.market_id AND m.commodity=s.commodity AND m.is_latest=1"
        " CROSS JOIN stations st ON st.market_id=s.market_id"
        " WHERE s.sold_at BETWEEN ? AND ? AND s.commodity IN (" + ",".join("?" for _ in goods) + ")",
        (iso_utc(now - age), iso_utc(now), *goods),
    )
    orders = {}
    sales = defaultdict(list)
    for row in recent:
        floor = floors.get(row["pad"], 0)
        if not floor:
            continue
        key = row["market_id"], row["commodity"]
        if key not in orders:
            orders[key] = (int(row["demand"] or 0), floor, confirmed_at(row))
        sales[key].append((row["sold_at"], row["tons"]))
    return {
        key
        for key, (demand, floor, at) in orders.items()
        if demand - _consumed_demand(at, sales[key], now, refill_minutes) < floor
    }


def _laser_goods_by_class(goods):
    by_class = {}
    for ore, classes in goods.items():
        for ring_class in classes:
            by_class.setdefault(ring_class, set()).add(ore)
    return by_class


def _laser_geology(
    conn, address, name, rings, rules, wanted, by_class, *, has_surveys=True, include_unclassified=False
):
    """Return eligible ores on classified rings and ores left to check on unclassified rings."""
    known, uncertain = set(), set()
    matches = []
    for ring in rings:
        if ring["kind"] != "ring":
            continue
        ores = wanted.intersection(by_class.get(ring["class"], ())) if ring["class"] else wanted
        if not ores:
            continue
        if ring["key"] and ring["class"]:
            matches.append((ring["key"], ores, known))
        elif include_unclassified:
            matches.append((ring["key"], ores, uncertain))
    if not matches:
        return known, uncertain
    surveys = _hotspots(conn, address, name)[1] if has_surveys else {}
    complete = []
    for key, ores, found in matches:
        if surveys.get(key, {}).get("coverage") == "complete":
            complete.append((key, ores, found))
        else:
            found.update(ores)
    if any(ores - found for _, ores, found in complete):
        notes = [dict(row) for row in repo.res_notes(conn, address)]
        catalog = [row for row in _res_evidence(conn, address, rules)[3] if row["kind"] == "catalog"]
        sites = _sites([], catalog, rings, rules, name, notes)
        named = _named_hotspots(rules, surveys, [site for site in sites if site["class"]])
        for key, ores, found in complete:
            found.update(
                ore
                for ore in ores - found
                if laser_hotspot_status(ore, key, surveys, sites, any_hotspot=ore not in named) != "absent"
            )
    return known, uncertain


def _discover_laser_sites(conn, systems, settings, rules, requirements, selection, commodities, now):
    goods = {
        ore: classes for ore, classes in rules.rings_for("laser").items() if commodities is None or ore in commodities
    }
    if not requirements or not goods:
        return
    by_class = _laser_goods_by_class(goods)
    floors = _laser_dock_floors(requirements)
    buyer_sql, buyer_params = _laser_buyer_query(floors, goods)
    buyer_sql += " AND s.system_address = ?"
    states = tuple(rules.hostile_states)
    targets = conn.execute(
        "SELECT s.system_address, s.name, s.powerplay_state, s.powers, s.conflict_progress, s.x, s.y, s.z"
        " FROM systems s WHERE (s.powerplay_state = 'Unoccupied'"
        " OR ((s.powerplay_state IS NULL OR s.controlling_power = ?"
        " OR s.powerplay_state IN (" + ",".join("?" for _ in states) + "))"
        " AND EXISTS (SELECT 1 FROM body_rings b WHERE b.system_address = s.system_address)))"
        " ORDER BY s.system_address",
        (settings.power, *states),
    )
    spent = _orders_below_effective_demand(
        conn, floors, goods, now or datetime.now(UTC), rules.state_prices.demand_refill_minutes
    )
    own = [
        power_loops.Place(a, n, (x, y, z), state)
        for a, n, x, y, z, state in repo.power_systems(conn, settings.power)
        if state in rules.mining_rules.acquisition_source_states
    ]
    surveyed = {row[0] for row in conn.execute("SELECT DISTINCT system_address FROM ring_signals")}

    def available(address, name, wanted):
        _, rings = _rings(conn, address, name)
        known, _ = _laser_geology(conn, address, name, rings, rules, wanted, by_class, has_surveys=address in surveyed)
        return known

    support_goods = {}
    all_goods = set(goods)

    def support_ores(place):
        if place.address not in support_goods:
            support_goods[place.address] = available(place.address, place.name, all_goods)
        return support_goods[place.address]

    for address, name, state, powers, conflict, x, y, z in targets:
        if address in systems:
            continue
        if state == "Unoccupied" and (
            None in (x, y, z) or not can_acquire(stored_powers(powers, conflict), settings.power)
        ):
            continue
        excluded = selection.excluded(address)
        ores = None
        # Discovery needs one compatible buyer. Detailed evaluation will still compare
        # every eligible market, commodity and ship for each admitted destination.
        for _, _, market, symbol, _price in conn.execute(buyer_sql, (*buyer_params, address)):
            if market in excluded or (market, symbol) in spent:
                continue
            if ores is None:
                if state == "Unoccupied":
                    target = power_loops.Place(address, name, (x, y, z), state)
                    ores = set().union(*(support_ores(place) for _, place in acquisition_sources(target, own, rules)))
                else:
                    ores = available(address, name, all_goods)
                if not ores:
                    break
            if symbol in ores:
                systems[address] = name
                break


def laser_market_prospects(
    conn,
    settings,
    rules,
    now,
    requirements,
    center,
    *,
    valid_days,
    address=None,
    excluded_requests=(),
    quote_dates=None,
):
    """Public buy orders worth a system lookup while their ring geology is unresolved."""
    laser_goods = rules.rings_for("laser")
    goods = rules.hotspots.intersection(laser_goods)
    if not requirements or not goods or center is None:
        return []
    selection = market_selection.load(conn)
    means = {**rules.gal_avg, **price_means(conn, rules)}
    minimums = {ore: means[ore] * rules.price_decay.boosted_level for ore in goods if means.get(ore, 0) > 0}
    if not minimums:
        return []
    floors = _laser_dock_floors(requirements)
    sql, params = _laser_buyer_query(floors, goods, minimums=minimums if address is None else None, dated=True)
    states = tuple(rules.hostile_states)
    states_sql = ",".join("?" for _ in states)
    sql += (
        f" AND (s.powerplay_state IS NULL OR s.powerplay_state IN ({states_sql}))"
        " AND s.name IS NOT NULL AND (s.enriched_at IS NULL OR s.enriched_at < ?)"
        " AND max(m.observed_at, m.last_confirmed_at) BETWEEN ? AND ?"
        " AND ((s.x - ?) * (s.x - ?) + (s.y - ?) * (s.y - ?) + (s.z - ?) * (s.z - ?)) <= ?"
    )
    x, y, z = center
    params += (
        *states,
        iso_utc(now - timedelta(days=valid_days)),
        iso_utc(now - timedelta(hours=settings.market_max_age_hours)),
        iso_utc(now),
        x,
        x,
        y,
        y,
        z,
        z,
        settings.bubble_radius_ly**2,
    )
    if address is not None:
        sql += " AND s.system_address = ?"
        params += (address,)
    from emerit.sources.spansh import recent_dump_attempts

    attempted = recent_dump_attempts(
        conn, iso_utc(now - timedelta(days=valid_days)), excluded_requests=excluded_requests
    )
    spent = _orders_below_effective_demand(conn, floors, goods, now, rules.state_prices.demand_refill_minutes)
    prices = defaultdict(dict)
    confirmed = {}
    for target, name, market, symbol, price, seen in conn.execute(sql, params):
        if (
            target in attempted
            or market in selection.excluded(target)
            or (market, symbol) in spent
            or rules.hq_power(name) is not None
        ):
            continue
        mean = means.get(symbol, 0)
        if rules.price_decay.level(price, mean) == "boosted":
            ores = prices[(target, name)]
            ores[symbol] = max(ores.get(symbol, (0, 0)), (price / mean, price))
            if quote_dates is not None:
                confirmed[target, symbol] = max(seen, confirmed.get((target, symbol), ""))
    by_class = _laser_goods_by_class(laser_goods)
    priorities = {}
    for (target, name), values in prices.items():
        if repo.empty_dump_recently(conn, target, now, valid_days):
            continue
        _, rings = _rings(conn, target, name)
        real_rings = [ring for ring in rings if ring["kind"] == "ring"]
        if not real_rings:
            unresolved = set(values)
        elif all(ring["key"] and ring["class"] for ring in real_rings):
            continue
        else:
            known, uncertain = _laser_geology(
                conn, target, name, real_rings, rules, set(values), by_class, include_unclassified=True
            )
            unresolved = uncertain - known
        if unresolved:
            priorities[(target, name)] = max(values[ore] for ore in unresolved)
            if quote_dates is not None:
                quote_dates[target] = max(confirmed[target, ore] for ore in unresolved)
    return sorted(priorities, key=lambda key: (-priorities[key][0], -priorities[key][1], key))


def _reference_position(conn: sqlite3.Connection, name: str) -> tuple[float, float, float] | None:
    row = repo.system_by_name(conn, name)
    if row is None or row["x"] is None:
        return None
    return (float(row["x"]), float(row["y"]), float(row["z"]))


def active_goals(conn: sqlite3.Connection, now: datetime) -> dict[tuple[str, str], dict[str, Any]]:
    """Objectifs communautaires en cours vus dans tes journaux, par (système, marché) en minuscules."""
    try:
        rows = conn.execute(
            "SELECT cgid, title, system_name, market_name, expiry, is_complete FROM community_goals"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    goals: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if row["is_complete"] or not row["expiry"]:
            continue
        try:
            expiry = parse_timestamp(row["expiry"])
        except ValueError:
            continue
        if expiry <= now:
            continue
        goals[((row["system_name"] or "").lower(), (row["market_name"] or "").lower())] = dict(row)
    return goals


def _res_evidence(
    conn: sqlite3.Connection, address: int, rules: GameRules
) -> tuple[str | None, str | None, str | None, list[dict[str, Any]]]:
    """Meilleur niveau de RES connu, sa source et sa date, plus le détail des preuves."""
    best: tuple[int, str, str, str] | None = None
    details: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT signal_class, last_seen_at, last_source, sightings FROM signal_sightings"
        " WHERE system_address = ? AND signal_class LIKE 'res%'",
        (address,),
    ):
        details.append({"kind": "signal", "class": row[0], "seen_at": row[1], "source": row[2], "sightings": row[3]})
        rank = RES_RANK.get(row[0], -1)
        key = (rank, row[1])
        if best is None or key > (best[0], best[2]):
            best = (rank, row[0], row[1], row[2])
    for row in conn.execute(
        "SELECT source, ring_name, material, res_level, overlap, note FROM site_catalog WHERE system_address = ?",
        (address,),
    ):
        details.append(
            {
                "kind": "catalog",
                "source": row[0],
                "ring": row[1],
                "material": row[2],
                "res_level": row[3],
                "overlap": row[4],
                "note": row[5],
            }
        )
        if row[3]:
            rank = RES_RANK.get(rules.res_class(row[3]) or row[3], -1)
            if best is None or rank > best[0]:
                best = (rank, rules.res_class(row[3]) or row[3], "", row[0])
    if best is None:
        return None, None, None, details
    return best[1], best[3], best[2] or None, details


def _system_hunting_ground(
    best: str | None,
    details: Sequence[Mapping[str, Any]],
    sites: Sequence[Mapping[str, Any]],
    name: str,
    rules: GameRules,
) -> str | None:
    """Exclude located evidence contradicted by the player's note about that ring."""
    absent = {site["key"] for site in sites if site["no_res"]}
    if not absent:
        return best
    levels = []
    for fact in details:
        if fact["kind"] == "drop" and not fact.get("valid"):
            continue
        ring = fact.get("ring") or fact.get("body_name")
        if ring and ring_key(ring, name) in absent:
            continue
        raw = fact.get("res_class") or fact.get("class") or fact.get("res_level")
        level = rules.res_class(raw) or raw
        if level in RES_RANK:
            levels.append(level)
    return max(levels, key=RES_RANK.__getitem__, default=None)


def _navigation_beacon(conn: sqlite3.Connection, address: int) -> str | None:
    """Use the latest documented beacon before falling back to the population."""
    row = conn.execute(
        "SELECT signal_class,last_seen_at FROM signal_sightings WHERE system_address=?"
        " AND signal_class IN ('nav_beacon','compromised_nav_beacon')"
        " UNION ALL SELECT site,killed_at FROM bounties WHERE system_address=?"
        " AND site IN ('nav_beacon','compromised_nav_beacon') ORDER BY 2 DESC,1 LIMIT 1",
        (address, address),
    ).fetchone()
    return row[0] if row else None


def _rings(conn: sqlite3.Connection, address: int, system_name: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Classes des anneaux planétaires du système (ceintures exclues) et détail de chaque anneau ou ceinture."""
    classes: set[str] = set()
    details: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT body_name, reserve_level, rings, observed_at, source, distance_ls FROM body_rings"
        " WHERE system_address = ?",
        (address,),
    ):
        try:
            rings = json.loads(row[2])
        except ValueError:
            rings = []
        for ring in rings if isinstance(rings, list) else []:
            if not isinstance(ring, dict):
                continue
            name = ring.get("name") if isinstance(ring.get("name"), str) else None
            normalized = normalize_ring_class(ring.get("class"))
            kind = "belt" if is_belt(name) else "ring"
            if normalized and kind == "ring":
                classes.add(normalized)
            details.append(
                {
                    "body": row[0],
                    "ring": name,
                    "key": ring_key(name, system_name) if kind == "ring" else None,
                    "kind": kind,
                    "class": normalized,
                    "reserve": normalize_reserve(row[1]),
                    "observed_at": row[3],
                    "source": row[4],
                    "distance_ls": row[5],
                }
            )
    return sorted(classes), details


def _complete_hotspot_surveys(rings, surveys):
    keys = [r.get("key") for r in rings if r["kind"] == "ring"]
    return bool(keys) and all(surveys.get(key, {}).get("coverage") == "complete" for key in keys)


def _prospecting(conn: sqlite3.Connection, address: int, system_name: str) -> dict[str, dict[str, Any]]:
    """Tes prospections par anneau (clé d'anneau) : astéroïdes prospectés, statistiques par marchandise et
    date de la dernière session de prospection (`at`)."""
    result: dict[str, dict[str, Any]] = {}
    for ring_name, asteroids, materials, started_at, covered in trials.prospecting_with_coverage(conn, address):
        key = ring_key(ring_name, system_name)
        if not key:
            continue
        entry = result.setdefault(
            key, {"ring": ring_name, "asteroids": 0, "materials": {}, "at": None, "legacy_complete": True}
        )
        entry["legacy_complete"] = entry["legacy_complete"] and covered
        entry["asteroids"] += asteroids
        if started_at and (entry["at"] is None or started_at > entry["at"]):
            entry["at"] = started_at
        for commodity, stats in materials.items():
            slot = entry["materials"].setdefault(commodity, {"hits": 0, "sum": 0.0, "max": 0.0, "motherlode": 0})
            slot["hits"] += int(stats["hits"])
            slot["sum"] += float(stats["sum"])
            slot["max"] = max(slot["max"], float(stats["max"]))
            slot["motherlode"] += int(stats.get("motherlode", 0))
    event_sums: dict[str, ProspectAggregate] = {}
    unavailable: set[str] = set()
    for ring_name, _count, aggregate in trials.prospecting_events(conn, address):
        key = ring_key(ring_name, system_name)
        if not key:
            continue
        if aggregate is None:
            unavailable.add(key)
            continue
        try:
            event_sums.setdefault(key, ProspectAggregate()).merge(aggregate)
        except ValueError:
            unavailable.add(key)
    for key, entry in result.items():
        aggregate = event_sums.get(key)
        complete = key not in unavailable and aggregate is not None and aggregate.events == entry["asteroids"]
        entry["event_evidence_received"] = complete
        if not entry["legacy_complete"]:
            for stats in entry["materials"].values():
                stats.update(hits=None, sum=None, max=None, motherlode=None)
        if complete and aggregate is not None:
            for commodity in aggregate.materials:
                entry["materials"].setdefault(commodity, {"hits": None, "sum": None, "max": None, "motherlode": None})
        for stats in entry["materials"].values():
            if stats["hits"] is None:
                stats["mean"] = None
            else:
                stats["mean"] = round(stats["sum"] / stats["hits"], 1) if stats["hits"] else 0.0
        for commodity, stats in entry["materials"].items():
            item = aggregate.materials.get(commodity) if complete and aggregate is not None else None
            share = aggregate.mass_fraction(commodity) if item is not None else None
            mean = (
                float(Fraction(item.known_sum_units, (1 << 1074) * item.known_events))
                if item and item.known_events
                else None
            )
            if mean == 0.0 and item and item.known_sum_units:
                mean = None
            stats.update(
                event_known=item.known_events if item else None,
                event_positive=item.positive_events if item else None,
                event_mean=mean,
                event_max=item.known_max if item else None,
                event_share=share,
            )
    return result


def _prospect_summary(
    sites: list[dict[str, Any]], prospecting: dict[str, dict[str, Any]], methods: frozenset[str] = frozenset({"laser"})
) -> str | None:
    keys = {s["key"] for s in sites}
    parts: list[str] = []
    for key, data in prospecting.items():
        if key not in keys or not data["asteroids"]:
            continue
        pieces: list[str] = []
        if "laser" in methods:
            top = sorted(
                (
                    (commodity, stats)
                    for commodity, stats in data["materials"].items()
                    if stats.get("event_share") is not None
                    and stats.get("event_positive")
                    and stats.get("event_mean") is not None
                ),
                key=lambda kv: (-kv[1]["event_positive"], kv[0]),
            )[:5]
            surface = _joined(
                ", ",
                (
                    prose.text(
                        N_("{0} {1}/{2} à {3}"),
                        _rank_native(prose.term("commodity", c, short=True), ""),
                        _rank_native(s["event_positive"], ""),
                        _rank_native(data["asteroids"], ""),
                        _rank_native(
                            prose.text(N_("< 0,1 %"))
                            if s["event_mean"] < 0.1
                            else prose.text(N_("{0} %"), _rank_native(s["event_mean"], ".1f")),
                            "",
                        ),
                    )
                    for c, s in top
                ),
            )
            pieces.append(surface or prose.text(N_("estimation de prospection indisponible")))
        if "core" in methods:
            cores = sorted(
                ((c, s) for c, s in data["materials"].items() if s.get("motherlode")),
                key=lambda kv: -kv[1]["motherlode"],
            )
            core_text = _joined(
                ", ",
                (
                    prose.text(
                        N_("{0} ×{1}"),
                        _rank_native(prose.term("commodity", c, short=True), ""),
                        _rank_native(s["motherlode"], ""),
                    )
                    for c, s in cores[:5]
                    if type(s.get("motherlode")) is int and 0 < s["motherlode"] <= data["asteroids"]
                ),
            )
            pieces.append(
                prose.text(N_("signalements de cœur non confirmés : {0}"), _rank_native(core_text, ""))
                if core_text
                else prose.text(N_("signalements de cœur indisponibles"))
            )
        if not pieces:
            continue
        text = _joined(prose.text(N_(" ; ")), pieces)
        parts.append(
            prose.plural_text(
                Nn_("{0} ({1} prospection) : {2}", "{0} ({1} prospections) : {2}"),
                prose.count_ref(1),
                _rank_native(data["ring"], ""),
                _rank_native(data["asteroids"], ""),
                _rank_native(text, ""),
            )
        )
    return _joined(prose.text(N_(" ; ")), parts) or None


def _ground_refined(
    conn: sqlite3.Connection, address: int, memo: dict[Any, Any] | None = None
) -> dict[str, dict[str, int]]:
    """Ce que tes sorties du Rhino ont raffiné sur chaque corps du système (nom en minuscules -> marchandise -> tonnes),
    essais compris : une marchandise trouvée sur un corps y est présente, quel que soit le rythme de la sortie."""
    out: dict[str, dict[str, int]] = {}
    if memo is None:
        memo = {}
    if "ground_session_filter" not in memo:
        memo["ground_session_filter"] = repo.ground_evidence_filter(conn, sessions=True)
    admitted, parameters = memo["ground_session_filter"]
    for row in conn.execute(
        "SELECT body_name, refined FROM mining_sessions WHERE system_address = ? AND vehicle IS NOT NULL AND tons > 0"
        f" AND {admitted}",
        (address, *parameters),
    ):
        try:
            refined = json.loads(row["refined"] or "{}")
        except ValueError:
            continue
        body = out.setdefault(str(row["body_name"] or "").strip().lower(), {})
        for commodity, tons in refined.items():
            body[str(commodity)] = body.get(str(commodity), 0) + int(tons or 0)
    return out


def _ground_noted(spots: Sequence[sqlite3.Row], deposits: Sequence[sqlite3.Row]) -> dict[str, set[str]]:
    """Les minerais que tu as notés sur chaque corps du système (facette « Au sol » ; nom du corps en minuscules ->
    marchandises), épuisés ou mis de côté compris : à ses emplacements (D215), et ses gisements notés au scanner ou
    qualifiés d'une capture d'écran (D229 ; une capture encore à qualifier ne dit aucun minerai). Un gisement vu dit le
    minerai présent sur le corps."""
    out: dict[str, set[str]] = {}
    for row in spots:
        try:
            entries = json.loads(row["deposits"] or "[]")
        except ValueError:
            continue
        body = out.setdefault(str(row["body_name"] or "").strip().lower(), set())
        for deposit in entries if isinstance(entries, list) else []:
            if isinstance(deposit, dict) and deposit.get("commodity"):
                body.add(str(deposit["commodity"]))
    for row in deposits:
        if row["commodity"]:
            out.setdefault(str(row["body_name"] or "").strip().lower(), set()).add(str(row["commodity"]))
    return out


def ground_seen_by_body(conn: sqlite3.Connection, address: int) -> dict[str, set[str]]:
    """Les minerais vus sur chaque corps du système, ceux que le score compte à plein (D224, D229 ; nom du corps en
    minuscules -> marchandises) : raffinés par tes sorties du Rhino, notés à un emplacement, notés au scanner ou
    qualifiés d'une capture. La facette « Au sol » les dit dans l'en-tête du corps."""
    refined = _ground_refined(conn, address)
    out = {body: {commodity for commodity, tons in mined.items() if tons > 0} for body, mined in refined.items()}
    for body, noted in _ground_noted(repo.ground_spots(conn, address), repo.ground_deposits(conn, address)).items():
        out.setdefault(body, set()).update(noted)
    for row in repo.ground_samples(conn, address):
        if row["reason"] == "harvest":
            sample = ground.sample_from_row(dict(row))
            for ore, _ in sample.minerals:
                out.setdefault(sample.body.strip().lower(), set()).add(ore)
    return out


def _ground_rigs(
    conn: sqlite3.Connection,
    address: int,
    rules: GameRules,
    spots: Sequence[sqlite3.Row],
    deposits: Sequence[sqlite3.Row],
    memo: dict[Any, Any] | None,
) -> dict[str, dict[str, int]]:
    """Project only systems with positioned harvests, once per ranking snapshot."""
    if memo is not None:
        if "positioned_harvest_systems" not in memo:
            memo["positioned_harvest_systems"] = {
                row[0]
                for row in conn.execute("SELECT DISTINCT system_address FROM ground_samples WHERE reason='harvest'")
            }
        if address not in memo["positioned_harvest_systems"]:
            return {}
        if ("ground_rigs", address) in memo:
            return memo["ground_rigs", address]
    samples: dict[str, list[ground.Sample]] = defaultdict(list)
    for row in repo.ground_samples(conn, address):
        if row["reason"] == "harvest":
            samples[row["body_name"]].append(ground.sample_from_row(dict(row)))
    counts = {}
    if samples:
        sorties = repo.ground_sorties(conn, address)
        for body, harvests in samples.items():
            visits = [ground.sortie_from_row(dict(row)) for row in sorties if row["body_name"] == body]
            noted = [ground.ground_deposit_from_row(dict(row)) for row in deposits if row["body_name"] == body]
            radius = ground.survey_radius(harvests, noted)
            rows = ground.body_rows(
                [ground.spot_from_row(dict(row)) for row in spots if row["body_name"] == body],
                harvests,
                radius=radius,
                deposits=noted,
                sorties=visits,
                carried=rules.rhino.max_rigs,
                deposit_reach=rules.rhino.deposit_radius_m,
                sortie_reach=rules.rhino.rig_range_m,
            )
            observed = {ore: 0 for sample in harvests for ore, _ in sample.minerals}
            observed.update(ground.working_rigs_by_commodity(rows, radius, rules.rhino.max_rigs, visits))
            counts[body.strip().lower()] = observed
    if memo is not None:
        memo["ground_rigs", address] = counts
    return counts


def _bodies(
    conn: sqlite3.Connection,
    address: int,
    system_name: str,
    rules: GameRules | None = None,
    memo: dict[Any, Any] | None = None,
) -> list[dict[str, Any]]:
    """Corps posables connus du système (scans, signaux FSS, Spansh), les plus riches en emplacements d'abord, avec ce
    que tes sorties du Rhino y ont raffiné (`refined`) et les minerais que tu as notés à leurs emplacements
    (`noted`)."""
    out: list[dict[str, Any]] = []
    refined = _ground_refined(conn, address, memo)
    spots, deposits = repo.ground_spots(conn, address), repo.ground_deposits(conn, address)
    noted = _ground_noted(spots, deposits)
    counts = _ground_rigs(conn, address, rules, spots, deposits, memo) if rules is not None else {}
    rows = list(repo.landable_bodies(conn, address))
    missing = refined.keys() | noted.keys() | counts.keys()
    if missing:
        missing.difference_update(str(row["body_name"] or "").strip().lower() for row in rows)
        missing.difference_update(("", system_name.strip().lower()))
    if missing:
        # An attributed personal observation can predate the first scan of the body.
        extra = conn.execute(
            "SELECT obs.body_name,b.body_id,b.body_class,b.planet_class,b.landable,b.distance_ls,b.gravity,"
            " b.mining_locations,b.observed_at,b.source FROM "
            "(SELECT body_name FROM ground_spots WHERE system_address=? "
            "UNION SELECT body_name FROM ground_deposits WHERE system_address=? "
            "UNION SELECT body_name FROM ground_samples WHERE system_address=? AND reason='harvest' "
            "UNION SELECT body_name FROM mining_sessions WHERE system_address=? AND vehicle IS NOT NULL AND tons>0"
            ") obs "
            "LEFT JOIN bodies b ON b.system_address=? AND b.body_name=obs.body_name COLLATE NOCASE "
            "WHERE b.landable IS NULL OR b.landable=1 OR b.mining_locations>0",
            (address,) * 5,
        )
        for row in extra:
            key = str(row["body_name"] or "").strip().lower()
            if key in missing:
                missing.remove(key)
                rows.append(row)
    for row in rows:
        body_key = str(row["body_name"] or "").strip().lower()
        out.append(
            {
                "body_id": row["body_id"],
                "name": row["body_name"],
                "short": body_short(row["body_name"], system_name)
                or prose.text(N_("corps {0}"), _rank_native(row["body_id"], "")),
                "class": row["body_class"],
                "planet_class": row["planet_class"],
                "landable": None if row["landable"] is None else bool(row["landable"]),
                "distance_ls": row["distance_ls"],
                "gravity": row["gravity"],
                "mining_locations": row["mining_locations"],
                "observed_at": row["observed_at"],
                "source": row["source"],
                "refined": refined.get(body_key, {}),
                "noted": sorted(noted.get(body_key, set())),
                **({"rigs_by_commodity": counts[body_key]} if counts.get(body_key) else {}),
            }
        )
    return out


def _planetary_summary(bodies: list[dict[str, Any]]) -> str | None:
    parts: list[str] = []
    for body in bodies[:3]:
        klass = body_class_text(body["class"])
        locations = body.get("mining_locations")
        where = (
            prose.plural_text(
                Nn_("{0} emplacement(s)", "{0} emplacement(s)"), prose.count_ref(0), _rank_native(locations, "")
            )
            if locations is not None
            else prose.text(N_("emplacements inconnus"))
        )
        gravity = (
            prose.text(N_(", {0} g"), _rank_native(body["gravity"], ".2f")) if body.get("gravity") is not None else ""
        )
        parts.append(
            prose.text(
                N_("{0} ({1}, {2}{3})"),
                _rank_native(body["short"], ""),
                _rank_native(klass, ""),
                _rank_native(where, ""),
                _rank_native(gravity, ""),
            )
        )
    return _joined(prose.text(N_(" ; ")), parts) or None


def _planetary_checks(
    candidate: Candidate, best: dict[str, Any], rules: GameRules, summary: trials.TrialSummary | None = None
) -> None:
    """Ce que le site planétaire dit du meilleur choix : corps retenu, emplacements d'extraction, rendement (tes sorties
    mesurées du Rhino dans `summary`, et ce que d'autres foreuses donneraient, `mining_loops.rig_projection`)."""
    body = best.get("body")
    commodity = prose.term("commodity", best["commodity"])
    if body:
        if prose.is_structured():
            candidate.evidence["site_display"] = {
                "kind": "body",
                "body_id": body["body_id"],
                "name": body.get("name"),
                "short": body["short"] if body.get("name") else None,
                "body_class": body["class"],
                "class_short": True,
            }
        candidate.site_label = prose.text(
            N_("{0} ({1})"),
            _rank_native(body["short"], ""),
            _rank_native(body_class_text(body["class"], short=True), ""),
        )
        # le corps retenu, cherchable par son nom et sa classe comme ceux du résumé
        names = candidate.site_names if candidate.site_names is not None else []
        if str(body["short"]) not in names:
            candidate.site_names = [*names, str(body["short"])]
        key = terms.canonical("body_class", body.get("class"))
        candidate.site_body_class = key
        if key and key not in candidate.body_classes:
            candidate.body_classes = sorted({*candidate.body_classes, key})
        gravity = (
            prose.text(N_(", {0} g"), _rank_native(body["gravity"], ".2f")) if body.get("gravity") is not None else ""
        )
        if body.get("mining_locations"):
            candidate.locations_seen = int(body["mining_locations"])
            candidate.add_check(
                prose.plural_text(
                    Nn_(
                        "{0} emplacement(s) d'extraction planétaire sur {1} ({2}{3}), signaux du {4}",
                        "{0} emplacement(s) d'extraction planétaire sur {1} ({2}{3}), signaux du {4}",
                    ),
                    prose.count_ref(0),
                    _rank_native(body["mining_locations"], ""),
                    _rank_native(body["short"], ""),
                    _rank_native(body_class_text(body["class"]), ""),
                    _rank_native(gravity, ""),
                    _rank_native(fmt_day(body["observed_at"]), ""),
                ),
                verified=True,
            )
        else:
            candidate.add_check(
                prose.text(
                    N_("emplacements d'extraction planétaire sur {0} à confirmer (signaux FSS du corps)"),
                    _rank_native(body["short"], ""),
                ),
                label=prose.text(
                    N_("emplacements d'extraction planétaire sur {0} à confirmer"), _rank_native(body["short"], "")
                ),
                detail=prose.text(N_("signaux FSS du corps")),
            )
    else:
        if prose.is_structured():
            candidate.evidence["site_display"] = {"kind": "missing"}
        candidate.site_label = prose.text(N_("corps posable ?"))
        candidate.add_check(
            prose.text(N_("corps posables du système (scan FSS sur place ou `emerit enrich`)")),
            label=prose.text(N_("corps posables du système")),
            kind="bodies",
            automatic=True,
            commands=("emerit enrich",),
        )
    if body and not ground_seen(best):
        # rien ne dit le minerai sur ce corps (D224) : le type du corps l'admet, le score le compte au plus bas
        candidate.add_check(
            prose.text(
                N_(
                    "présence de {0} sur {1} supposée d'après le type du corps : en "
                    "repérer les gisements au Rhino (une foreuse comptée)"
                ),
                _rank_native(commodity, ""),
                _rank_native(body["short"], ""),
            ),
            label=prose.text(
                N_("présence de {0} sur {1} supposée d'après le type du corps"),
                _rank_native(commodity, ""),
                _rank_native(body["short"], ""),
            ),
            detail=prose.text(N_("en repérer les gisements au Rhino (une foreuse comptée)")),
            kind="prospect",
        )
    projection = mining_loops.rig_projection(summary, rules.rhino) if summary is not None else None
    if projection is not None:
        label, detail = mining_loops.rig_projection_parts(projection)
        candidate.add_check(mining_loops.rig_projection_text(projection), label=label, detail=detail, verified=True)
        return
    candidate.add_check(
        prose.plural_text(
            Nn_(
                "rendement du Rhino en {0} sur {1} à mesurer (aucune sortie mesurée : au moins {2} récoltes)",
                "rendement du Rhino en {0} sur {1} à mesurer (aucune sortie mesurée : au moins {2} récoltes)",
            ),
            prose.count_ref(2),
            _rank_native(commodity, ""),
            _rank_native(body["short"] if body else prose.text(N_("le corps")), ""),
            _rank_native(rules.rhino.min_collections, ""),
        ),
        label=prose.text(
            N_("rendement du Rhino en {0} sur {1} à mesurer (aucune sortie mesurée"),
            _rank_native(commodity, ""),
            _rank_native(body["short"] if body else prose.text(N_("le corps")), ""),
        ),
        detail=prose.plural_text(
            Nn_("au moins {0} récoltes)", "au moins {0} récoltes)"),
            prose.count_ref(0),
            _rank_native(rules.rhino.min_collections, ""),
        ),
    )


def _sites(
    drops: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    ring_details: list[dict[str, Any]],
    rules: GameRules,
    system_name: str,
    notes: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Anneaux qui portent un site : ceux de tes drops, ceux que nomment les listes et ceux de tes notes (RES vu
    dans la carte du système, ou « aucun RES »), avec leur classe si connue."""
    index = {d["key"]: d for d in ring_details if d.get("kind") == "ring" and d.get("key")}
    sites: dict[str, dict[str, Any]] = {}

    def site_for(key: str, name: str | None) -> dict[str, Any]:
        ring = index.get(key)
        return sites.setdefault(
            key,
            {
                "key": key,
                "ring": ring["ring"] if ring else name,
                "class": ring["class"] if ring else None,
                "reserve": ring["reserve"] if ring else None,
                "res_class": None,
                "no_res": False,
                "sources": [],
            },
        )

    def raise_res(site: dict[str, Any], klass: str | None) -> None:
        if klass and RES_RANK.get(klass, -1) > RES_RANK.get(site["res_class"] or "", -1):
            site["res_class"] = klass

    for drop in drops:
        key = ring_key(drop.get("body_name"), system_name)
        if not key:
            continue
        site = site_for(key, drop.get("body_name"))
        site["sources"].append({"kind": "drop", "at": drop.get("at"), "res_class": drop.get("res_class")})
        raise_res(site, drop.get("res_class"))
    for entry in catalog:
        key = ring_key(entry.get("ring"), system_name)
        if not key:
            continue
        site = site_for(key, entry.get("ring"))
        site["sources"].append(
            {
                "kind": "catalog",
                "source": entry.get("source"),
                "material": entry.get("material"),
                "res_level": entry.get("res_level"),
                "overlap": entry.get("overlap"),
            }
        )
        level = entry.get("res_level")
        raise_res(site, rules.res_class(level) or (level if level in RES_RANK else None))
    for note in notes or []:
        key = ring_key(note.get("body_name"), system_name)
        if not key:
            continue
        site = site_for(key, note.get("body_name"))
        level = note.get("res_class")
        if level == "none":  # ta note l'emporte sur une liste : cet anneau n'a pas de RES
            site["sources"].append({"kind": "note", "at": note.get("noted_at"), "res_class": None})
            site["res_class"], site["no_res"] = None, True
        elif level in RES_RANK:
            site["sources"].append(
                {
                    "kind": "note",
                    "at": note.get("noted_at"),
                    "res_class": level,
                    "material": note.get("material") or "",
                }
            )
            site["no_res"] = False
            raise_res(site, level)
    return sorted(sites.values(), key=lambda s: (-RES_RANK.get(s["res_class"] or "", -1), s["ring"] or ""))


def _stations(conn: sqlite3.Connection, address: int) -> list[sqlite3.Row]:
    """Stations d'un système, avec la faction qui tient chacune et l'état de cette faction au dernier saut connu."""
    return conn.execute(
        "SELECT s.system_address, s.market_id, s.station_name, s.station_type, s.dist_from_star_ls,"
        " MAX(s.is_carrier, COALESCE(m.is_carrier, 0)) AS is_carrier,"
        " s.is_stronghold_carrier, s.faction_state, s.faction_state_at, s.economy, s.status, s.body_name,"
        " s.controlling_faction, s.services, s.services_at, f.state AS faction_display,"
        " f.active_states AS faction_active,"
        " f.observed_at AS faction_observed_at, f.active_states_observed AS faction_active_observed,"
        " s.faction_state_observed,"
        f" s.last_seen_at, {_STATION_PAD_SQL} AS max_pad"
        " FROM stations s LEFT JOIN markets m ON m.market_id = s.market_id LEFT JOIN system_factions f"
        " ON f.system_address = s.system_address AND f.faction = s.controlling_faction"
        " WHERE s.system_address = ?",
        (address,),
    ).fetchall()


def _services(station: Mapping[str, Any] | sqlite3.Row) -> Any:
    """Les services d'une station (liste JSON), None quand la ligne ne les porte pas."""
    keys = station.keys()
    return station["services"] if "services" in keys else None


# un état relevé moins d'une heure après un prix lui est contemporain : amarrage, marché et saut arrivent ensemble
STATE_PRICE_TOLERANCE = timedelta(hours=1)
BGS_STATE_CONFLICT = N_("relevés BGS contradictoires, ajustement du prix selon l’état indisponible")


def station_now(
    station: Mapping[str, Any] | sqlite3.Row, *, qualify: Callable[[dict[str, Any]], None] | None = None
) -> dict[str, Any] | None:
    """Use the latest informative owner reading. Only simultaneous sources can complete each other."""
    keys = set(station.keys())

    def get(key: str) -> Any:
        return station[key] if key in keys else None

    faction = get("controlling_faction")
    listed = None
    if faction and get("faction_observed_at"):
        try:
            active = json.loads(get("faction_active"))
        except (TypeError, ValueError):
            active = None
        states = [s for s in bgs_states(active if isinstance(active, list) else []) if s != "None"]
        display = bgs_state(get("faction_display"))
        marker = get("faction_active_observed")
        if marker == 1 and display == "None" and states:
            # Older display conventions substitute "None" for an omitted primary state.
            display = None
        consistent = isinstance(active, list) and (not display or display in (states or ["None"]))
        legacy = marker is None and len(states) <= 1
        complete = consistent and marker != 0 and not legacy
        if display and display != "None" and display not in states:
            states.append(display)
        listed = {
            "state": display or (states[0] if states else "None"),
            "states": states,
            "at": str(get("faction_observed_at")),
            "complete": complete,
            "legacy_state": legacy,
            "system_address": get("system_address"),
            "faction": faction,
            "source": "saut",
        }
    single = None
    state = bgs_state(get("faction_state"))
    if state and get("faction_state_at"):
        single = {
            "state": state,
            "states": [] if state == "None" else [state],
            "at": str(get("faction_state_at")),
            # « None » affiché : aucun état actif, la liste est complète ; un autre état peut en cacher d'autres
            "complete": state == "None" and get("faction_state_observed") == 1,
            "legacy_state": state == "None" and get("faction_state_observed") is None,
            "system_address": get("system_address"),
            "faction": faction,
            "source": "amarrage",
        }
    if qualify is not None:
        if listed is not None:
            qualify(listed)
        if single is not None:
            qualify(single)
    if listed is None:
        return single
    if single is None:
        return listed
    if listed["at"] == single["at"]:
        merged = faction_states.StateReading.merged(
            faction_states.StateReading(frozenset(item["states"]), item["complete"], bool(item.get("state_conflict")))
            for item in (listed, single)
        )
        reading = single if single["complete"] and not listed["complete"] else listed
        if merged.contested:
            reading.update(state_conflict=True, complete=False, states=[], state=None)
        elif merged.states:
            reading["states"] = sorted(merged.states)
            if reading["state"] not in merged.states:
                reading["state"] = reading["states"][0]
        return reading
    older, newer = (listed, single) if listed["at"] < single["at"] else (single, listed)
    if not (newer["complete"] or newer["states"] or newer.get("state_conflict")):
        return older
    if newer["complete"] and older["complete"] and set(older["states"]) == set(newer["states"]):
        newer["since"] = older["at"]
    elif newer["states"] and not older.get("state_conflict") and (older["complete"] or older["states"]):
        newer["earlier_reading"] = {key: older[key] for key in ("at", "states", "complete")}
    return newer


def _witnessed_bid_transition(
    row: Mapping[str, Any],
    current: Mapping[str, Any],
    table: StatePrices,
    mean: int,
    observed: str,
    since: str | None,
    witnessed: Callable[[int, frozenset[str], str, str], bool] | None,
) -> tuple[DownwardPrice, DownwardPrice] | None:
    """Price a witnessed change of regime consistently on either side of the quote's age threshold."""
    previous = current.get("previous")
    market = row.get("market_id")
    if not (
        witnessed
        and market
        and previous
        and current["complete"]
        and since
        and previous["first"] <= observed <= previous["last"] < since <= current["at"]
    ):
        return None
    commodity = row["commodity"]
    if not set(previous["states"]).union(current["states"]) <= table.ratios.get(commodity, {}).keys():
        return None
    models = []
    for states in (previous["states"], current["states"]):
        regime = table.expected(commodity, states, complete=True)
        model = table.downward_price(commodity, states, regime[1], mean) if regime else None
        if model is None:
            return None
        models.append(model)
    before, after = models
    price = row["sell_price"]
    if after.ratio > before.ratio * table.margin:
        old_price = mean * before.ratio
        if not (
            _buys(row, table.sibling_min_bracket)
            and old_price / table.margin <= price <= old_price * table.margin
            and round(mean * after.ratio) > price * table.margin
        ):
            return None
    elif before.ratio <= after.ratio * table.margin or price <= after.upper:
        return None
    if not witnessed(int(market), frozenset(previous["states"]), observed, previous["last"]):
        return None
    return before, after


def state_price(
    row: Mapping[str, Any],
    now_state: Mapping[str, Any] | None,
    rules: GameRules,
    means: Mapping[str, int],
    now: datetime | None = None,
    *,
    witnessed: Callable[[int, frozenset[str], str, str], bool] | None = None,
) -> dict[str, Any] | None:
    """Estimate a direct order from the controlling faction's measured price regime.

    A lower regime can cap the former price. An increase requires observations of both regimes,
    a high-demand order confirmed under the previous one and a price representative of that regime.
    """
    if now_state is None or now_state.get("state_conflict") or not now_state["states"] and not now_state["complete"]:
        return None
    price = row.get("sell_price")
    observed = confirmed_at(row)
    commodity = str(row.get("commodity") or "")
    if (price or 0) <= 0 or not observed:
        return None
    table = rules.state_prices
    if (validity := ranking_refresh.observing.get()) is not None:
        validity.means.add(commodity)
    mean = means.get(commodity) or table.means.get(commodity)
    if not mean:
        return None
    found = table.expected(commodity, now_state["states"], complete=bool(now_state["complete"]))
    if found is None:
        return None
    ratio, state = found
    since = (now_state.get("active_since") or {}).get(state) or now_state.get("since")
    try:
        when = parse_timestamp(str(observed))
        latest = parse_timestamp(str(now_state["at"]))
        after = parse_timestamp(str(since)) - when if since else latest - when
    except ValueError:
        return None
    if now is not None and latest > now and (validity := ranking_refresh.observing.get()) is not None:
        validity.limit((latest - now).total_seconds())
    if after <= STATE_PRICE_TOLERANCE or now is not None and latest > now:
        return None  # le prix est aussi récent que l'état : il le reflète déjà
    age = age_hours(now, confirmed_at(row)) if now is not None else None
    previous = now_state.get("previous")
    recent = age is not None and age < table.min_age_hours
    transition = _witnessed_bid_transition(row, now_state, table, mean, observed, since, witnessed)
    if recent and transition is None:
        return None
    if transition:
        ratio = transition[1].ratio
    expected = round(mean * ratio)
    uplift = expected > float(price) * table.margin
    model = transition[1] if transition else None
    if not uplift:
        model = model or table.downward_price(commodity, now_state["states"], state, mean)
        if model is None or price <= model.upper:
            return None
        ratio = model.ratio
        expected = round(mean * ratio)
        if expected >= price:
            return None

    def same_regime(states: Sequence[str], complete: bool) -> bool:
        if table.expected(commodity, states, complete=complete) != found:
            return False
        if model is None or set(bgs_states(states)) == set(bgs_states(now_state["states"])):
            return True
        former_model = table.downward_price(commodity, states, state, mean)
        return not model.combined and not (former_model and former_model.combined)

    earlier = now_state.get("earlier_reading")
    if earlier and earlier["at"] <= observed and same_regime(earlier["states"], earlier["complete"]):
        return None
    if (
        transition is None
        and previous
        and previous["first"] <= observed <= previous["last"]
        and same_regime(previous["states"], True)
    ):
        return None
    if transition is not None:
        previous_ratio = transition[0].ratio
    elif uplift:
        if not (
            previous
            and now_state["complete"]
            and set(previous["states"]).union(now_state["states"]) <= set(table.ratios.get(commodity, {}))
            and _buys(row, table.sibling_min_bracket)
            and previous["first"] <= observed <= previous["last"]
        ):
            return None
        former = table.expected(commodity, previous["states"], complete=True)
        if not former or former[1] == state or ratio <= former[0] * table.margin:
            return None
        previous_ratio = former[0]
        former_price = mean * previous_ratio
        if not former_price / table.margin <= price <= former_price * table.margin:
            return None
    return {
        "seen_price": int(price),
        "price": expected,
        "ratio": round(ratio, 3),
        **({"previous": previous, "previous_ratio": previous_ratio} if uplift else {}),
        **({"previous_states": list(previous["states"])} if transition else {}),
        **({"combined": True} if model and model.combined else {}),
        "state": state,
        "states": list(now_state["states"]),
        "faction": now_state.get("faction"),
        "state_at": now_state["at"],
        "source": now_state.get("source"),
        "mean": int(mean),
    }


STATE_PRICE_WORDS = N_(
    "{7} achetait à {0} cr/t ({6}). Le dernier relevé {2} ({3}) indique {1}. "
    "Si cet état persiste, la vente est estimée à {4} cr/t pour le calcul des mérites "
    "({5} fois le prix moyen galactique)"
)


COMBINED_PRICE_WORDS = N_(
    "{7} achetait à {0} cr/t ({6}). Le relevé {2} ({3}) indique {1}. "
    "Si ces états persistent ensemble, le calcul des mérites retient ≈ {4} cr/t, d’après la médiane mesurée "
    "pour cette combinaison ({5} fois le prix moyen galactique)."
)


def sale_price_adjustment(quote: Mapping[str, Any], *, fallback_date: str | None = None) -> dict[str, Any] | None:
    """Describe the correction using the direct reading for the very same sale."""
    state = quote.get("state_price")
    if not state:
        return quote.get("price_decay") or None
    return {
        **state,
        "station": quote.get("station") or state.get("station"),
        "confirmed_at": (
            quote.get("confirmed_at")
            or state.get("confirmed_at")
            or quote.get("observed_at")
            or state.get("observed_at")
            or fallback_date
        ),
    }


def _state_price_stamp(stamp: Any, lang: Lang | None = None) -> Any:
    """Render both calendar dates in UTC, even when a historical quote lacks a confirmation."""
    try:
        moment = parse_timestamp(stamp).astimezone(UTC) if isinstance(stamp, str) else None
    except (ValueError, OverflowError):
        moment = None
    if moment is None:
        value = Msg(N_("date inconnue"))
    else:
        value = Msg(N_("{0}/{1} {2} UTC"), Day(moment), str(moment.year), f"{moment:%H:%M}")
    if lang is None and prose.is_structured():
        return prose.owned(value)
    return value.render(lang)


def _state_price_words(info: Mapping[str, Any]) -> str:
    if "previous_states" in info:
        return N_(
            "{7} achetait à {0} cr/t ({6}). Les états relevés pour la faction à cette date étaient « {8} ». "
            "Le relevé {2} ({3}) indique désormais {1}. "
            "Si ces conditions persistent, le calcul des mérites retient un prix estimé de {4} cr/t "
            "({5} fois le prix moyen galactique)."
        )
    return COMBINED_PRICE_WORDS if info.get("combined") else STATE_PRICE_WORDS


def _state_price_source(info: Mapping[str, Any]) -> str:
    if info.get("source") == "saut":
        return N_("au saut")
    if info.get("source") == "amarrage":
        return N_("à l'amarrage")
    return N_("disponible")


def _state_price_ui(info: Mapping[str, Any], ui: Lang, code: str | None) -> str:
    """Render the existing state-price explanation with its native casts and formats."""
    faction = info.get("faction")
    who = _shared_display(faction, ui, code) if faction else ui.tr(N_("la faction de la station"))
    if info.get("state") == "None":
        what = ui.tr(N_("{0} sans état qui monte les prix ({1})")).format(
            who, states_label(info.get("states"), code, ui_lang=ui)
        )
    else:
        label = (
            states_label(info["states"], code, ui_lang=ui)
            if info.get("combined") or "previous_states" in info
            else state_label(info.get("state"), code, ui_lang=ui)
        )
        what = ui.tr(N_("{0} en {1}")).format(who, label)
    when = _state_price_stamp(info.get("state_at"), ui)
    how = ui.tr(_state_price_source(info))
    previous = (states_label(info["previous_states"], code, ui_lang=ui),) if "previous_states" in info else ()
    return ui.tr(_state_price_words(info)).format(
        ui.quantity(int(info["seen_price"])),
        what,
        how,
        when,
        ui.quantity(int(info["price"])),
        ui.decimal(float(info["ratio"]), 2),
        _state_price_stamp(info.get("confirmed_at") or info.get("observed_at"), ui),
        _shared_display(info["station"], ui, code) if info.get("station") else ui.tr(N_("La station")),
        *previous,
    )


def state_price_text(
    info: Mapping[str, Any],
    now: datetime | None = None,
    *,
    ui_lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Separate the price read at the station from the estimate conditional on its owner's last known state."""
    if ui_lang is not None:
        return _state_price_ui(info, ui_lang, terms_code)
    who = info.get("faction") or prose.text(N_("la faction de la station"))
    if info.get("state") == "None":
        what = prose.text(
            N_("{0} sans état qui monte les prix ({1})"),
            _rank_native(who, ""),
            _rank_native(states_label(info.get("states"), None), ""),
        )
    else:
        label = (
            states_label(info["states"], None)
            if info.get("combined") or "previous_states" in info
            else state_label(info.get("state"), None)
        )
        what = prose.text(N_("{0} en {1}"), _rank_native(who, ""), _rank_native(label, ""))
    when = _state_price_stamp(info.get("state_at"))
    how = prose.text(_state_price_source(info))
    previous = (_rank_native(states_label(info["previous_states"], None), ""),) if "previous_states" in info else ()
    return prose.text(
        _state_price_words(info),
        prose.legacy_decimal_replace(_rank_native(int(info["seen_price"]), ","), ",", " "),
        _rank_native(what, ""),
        _rank_native(how, ""),
        _rank_native(when, ""),
        prose.legacy_decimal_replace(_rank_native(int(info["price"]), ","), ",", " "),
        prose.legacy_decimal_replace(_rank_native(float(info["ratio"]), ".2f")),
        _state_price_stamp(info.get("confirmed_at") or info.get("observed_at")),
        _rank_native(info.get("station") or prose.text(N_("La station")), ""),
        *previous,
    )


@dataclass(frozen=True, slots=True)
class ActivityScore:
    """Ce qu'une activité rapporte ici, en mérites par heure, et d'où vient le chiffre.

    `blocked` : l'activité paie d'ordinaire dans ce type de cible, mais rien ici (carrier forteresse de la puissance
    qui tient le système, minage d'un système inoccupé sans appui à portée) ; la ligne reste lisible, jamais retenue.
    `avoided` : elle paierait, mais la règle de la faction suivie l'écarte ici (décision 6) ; la ligne garde son
    rendement et son motif, lisible et grisée, jamais retenue.
    `parts` : les activités qu'une ligne combinée réunit (la boucle « Rapports + biens peu chers ») ; elle ne compte
    que si toutes sont cochées, et ce qui annule l'une l'annule."""

    key: str
    label: str
    merits_per_hour: float | None
    confidence: str | None = None
    detail: str = ""
    blocked: str | None = None
    avoided: str | None = None
    parts: tuple[str, ...] = ()
    # Non-mining provenance: "measured" or "rules", independently of displayed detail; None when unavailable.
    source: str | None = None
    market_selections: tuple[dict[str, Any], ...] = ()
    decision_state: str | None = None
    plan: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "merits_per_hour": self.merits_per_hour,
            "confidence": self.confidence,
            "detail": self.detail,
            "source": self.source,
        }
        if self.blocked:
            data["blocked"] = self.blocked
        if self.avoided:
            data["avoided"] = self.avoided
        if self.parts:
            data["parts"] = list(self.parts)
        if self.market_selections:
            data["market_selections"] = list(self.market_selections)
        if self.decision_state is not None:
            data["decision_state"] = self.decision_state
        if self.plan and self.merits_per_hour is not None and not self.blocked:
            data["plan"] = self.plan
        return data


# ce qui annule une activité ici : clé de `ActivityScore.blocked`
CARRIER_BLOCK = "stronghold_carrier"
ACQUISITION_MINING_BLOCK = "acquisition_mining"
MINING_TARGET_BLOCK = "effect_ineligible"
# ce qui l'écarte sans l'annuler : la règle de la faction suivie (décision 6), clé de `ActivityScore.avoided`
FOLLOWED_FACTION_AVOID = "followed_faction"


def ports_followed(stations: Iterable[Mapping[str, Any] | sqlite3.Row], faction: str | None) -> bool:
    """La faction suivie possède-t-elle les ports orbitaux du système (holo-écrans, décision 6) ? Il en faut au moins
    un dont le propriétaire est connu, et tous ceux qui sont connus sont à elle : un port d'une autre faction laisse le
    piratage possible ailleurs dans le système. Les porte-vaisseaux n'ont pas d'holo-écran."""
    if not faction:
        return False
    owners = [
        station["controlling_faction"]
        for station in stations
        if is_orbital_port(station["station_type"]) and not station["is_carrier"]
    ]
    known = [owner for owner in owners if owner]
    return bool(known) and all(same_faction(owner, faction) for owner in known)


def followed_conduct(
    evidence: Mapping[str, Any] | None, pp_activity: str | None, rules: GameRules
) -> tuple[str | None, dict[str, str]]:
    """(faction suivie, sa règle ici activité par activité : clé -> « avoid » ou « warn ») d'après ce que l'évaluation
    a noté dans l'évidence (`jurisdiction` : la faction, si elle contrôle le système, si elle possède ses ports)."""
    held = (evidence or {}).get("jurisdiction") or {}
    faction = held.get("faction")
    if not faction:
        return None, {}
    conduct = rules.followed_conduct(pp_activity, system=bool(held.get("system")), port=bool(held.get("port")))
    return str(faction), conduct


def followed_avoided(candidate: Candidate, rules: GameRules) -> dict[str, str]:
    """Activités que la règle de la faction suivie écarte ici (décision 6) : clé -> motif. La faction et ses ports sont
    notés dans l'évidence au moment de l'évaluation (`jurisdiction`)."""
    faction, conduct = followed_conduct(candidate.evidence, candidate.pp_activity, rules)
    return {
        key: prose.text(N_("écartée ici : {0}"), _rank_native(_followed_reason(rules, key, str(faction)), ""))
        for key, value in conduct.items()
        if value == "avoid"
    }


def _followed_reason(rules: GameRules, key: str, faction: str) -> Any:
    """Use the actual rule hook once; only the bundled receipt owns its template."""
    activity = rules.activities[key]
    rendered = activity.followed_reason(faction)
    source = prose.rules_source_for(rules)
    if source is not None and source.bundled:
        return prose.owned(Rule(activity.followed_faction_reason, faction=faction))
    return rendered


def followed_warning(
    evidence: Mapping[str, Any] | None, pp_activity: str | None, power: str | None, rules: GameRules, key: str
) -> str | None:
    """L'avertissement de la faction suivie quand elle fait la loi ici et que l'activité `key` y est gardée avec lui
    (décision 6 : « Tuer des vaisseaux de puissance ») ; None sinon. Les mêmes mots que la carte de Stratégie."""
    faction, conduct = followed_conduct(evidence, pp_activity, rules)
    if faction is None or conduct.get(key) != "warn":
        return None
    return jurisdiction_msg(faction, power) if prose.is_structured() else jurisdiction_warning(faction, power)


def _or_labels(labels: Sequence[str]) -> str:
    """« A », « A et B », « A, B et C »."""
    names = [_candidate_text(label) for label in labels if label]
    if len(names) <= 1:
        return _joined("", names)
    return prose.add(prose.add(_joined(", ", names[:-1]), prose.text(N_(" et "))), names[-1])


def carrier_pays_text(
    rules: GameRules, power: str | None, lang: str | None = None, *, ui_lang: Lang | None = None
) -> str:
    """« en déstabilisation, seules « A » et « B » y paient encore » : ce que le carrier forteresse de `power` laisse
    payer, d'après le catalogue des activités (celles qui y résistent et qui déstabilisent cette puissance ; la chasse
    aux primes ne déstabilise que chez Archon Delaine)."""
    if ui_lang is not None:
        keys = [a.key for a in rules.carrier_proof_activities() if a.pays("undermining", power)]
        effect = Term("effect", "undermining")
        message = (
            Plural(*CARRIER_PAYS_WORDS, len(keys), effect, _OrLabels(keys)) if keys else Msg(CARRIER_NONE_WORDS, effect)
        )
        return message.render(ui_lang, lang if lang is not None else terms.current())
    proof = [
        prose.text(N_("« {0} »"), _rank_native(prose.term("activity", a.key, lang), ""))
        for a in rules.carrier_proof_activities()
        if a.pays("undermining", power)
    ]
    effect = effect_text("undermining", lang)  # « déstabilisation » en français, le terme du client
    if not proof:
        return prose.text(N_("en {0}, aucune activité n'y paie"), _rank_native(effect, ""))
    if prose.is_structured():
        return prose.plural_text(CARRIER_PAYS_WORDS, len(proof), _rank_native(effect), _rank_native(_or_labels(proof)))
    alone = "seule" if len(proof) == 1 else "seules"
    verb = "paie" if len(proof) == 1 else "paient"
    return f"en {effect}, {alone} {_or_labels(proof)} y {verb} encore"


def carrier_word(lang: str | None = None) -> str:
    """Le porte-vaisseaux de forteresse d'une puissance, dans les termes d'un client (D222, 6 octobre 2026) :
    « Porte-vaisseaux de forteresse », « Stronghold Carrier » ; il garde sa forme au milieu d'une phrase, comme tout
    terme d'un client (`terms.inline`)."""
    rendered = terms.inline("item", "stronghold_carrier", lang)
    return _InlineTerm("item", "stronghold_carrier", lang) if prose.is_structured() else rendered


def carrier_text(rules: GameRules, power: str | None, lang: str | None = None) -> str:
    """« Porte-vaisseaux de forteresse d'Archon Delaine connu : en déstabilisation, seules … y paient encore » (I3),
    les activités dans les termes de `lang` (None : ceux de l'affichage ; les cartes de Stratégie passent par
    `carrier_msg`)."""
    if power:
        native_owner = _rank_native(of_name(power), "")
        owner = prose.text(
            N_(" {0}"), prose.owned(Of(power)) if prose.is_structured() and type(power) is str else native_owner
        )
    else:
        owner = ""
    return prose.text(
        N_("{0}{1} connu : {2}"),
        _rank_native(carrier_word(lang), ""),
        _rank_native(owner, ""),
        _rank_native(carrier_pays_text(rules, power, lang), ""),
    )


CARRIER_WORDS = N_("Porte-vaisseaux de forteresse {0} connu : {1}")
CARRIER_ANY_WORDS = N_("Porte-vaisseaux de forteresse connu : {0}")
CARRIER_NONE_WORDS = N_("en {0}, aucune activité n'y paie")
CARRIER_PAYS_WORDS = Nn_("en {0}, seule {1} y paie encore", "en {0}, seules {1} y paient encore")
OR_LAST_WORDS = N_("{0} et {1}")


class _OrLabels(Arg):
    """« « A » », « « A » et « B » », « « A », « B » et « C » » : les activités citées, entre guillemets, dans la langue
    du message."""

    __slots__ = ("keys",)

    def __init__(self, keys: Sequence[str]) -> None:
        self.keys = tuple(keys)

    def render(self, lang: Lang, code: str) -> str:
        names = [lang.quote(terms.term("activity", key, code)) for key in self.keys]
        if len(names) <= 1:
            return "".join(names)
        return lang.tr(OR_LAST_WORDS).format(", ".join(names[:-1]), names[-1])


def carrier_msg(rules: GameRules, power: str | None) -> Msg:
    """`carrier_text` en message, rendu dans la langue et les termes de qui montre la carte de Stratégie (C2)."""
    keys = [a.key for a in rules.carrier_proof_activities() if a.pays("undermining", power)]
    effect = Term("effect", "undermining")
    pays = Plural(*CARRIER_PAYS_WORDS, len(keys), effect, _OrLabels(keys)) if keys else Msg(CARRIER_NONE_WORDS, effect)
    return Msg(CARRIER_WORDS, Of(power), pays) if power else Msg(CARRIER_ANY_WORDS, pays)


OWN_CARRIER_TEXT = "le tien, qui ne gêne pas ton renforcement"


def carrier_effect(
    c: Mapping[str, Any],
    evidence: Mapping[str, Any],
    rules: GameRules,
    *,
    ui_lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Ce que fait ici un carrier forteresse connu, dit comme l'évaluation l'a compté (I2, I3) : un système écarté le
    reste ; le carrier de ta puissance ne gêne pas ton renforcement ; celui de l'adversaire annule la déstabilisation
    activité par activité, et la phrase dit ce qui paie encore."""
    if ui_lang is not None:
        if c.get("status") == "exclu":
            return ui_lang.tr(N_("système écarté par règle"))
        if c.get("pp_activity") == "reinforcement":
            return ui_lang.tr(N_("le tien, qui ne gêne pas ton {0}")).format(
                terms.inline("effect", "reinforcement", terms_code)
            )
        if evidence.get("carrier_blocks"):
            return carrier_pays_text(rules, c.get("controlling_power"), terms_code, ui_lang=ui_lang)
        return ui_lang.tr(N_("sans effet sur le score ici"))
    if c.get("status") == "exclu":
        return "système écarté par règle"
    if c.get("pp_activity") == "reinforcement":
        return OWN_CARRIER_TEXT
    if evidence.get("carrier_blocks"):
        return carrier_pays_text(rules, c.get("controlling_power"))
    return "sans effet sur le score ici"


def acquisition_text(rules: GameRules) -> str:
    """Le minage d'un système inoccupé : la règle du jeu, puis ce qu'Emerit en fait (miner dans l'appui, vendre ici)."""
    mining = rules.mining_rules
    ranges = [
        prose.text(
            N_("un {0} à {1} AL au plus"),
            _rank_native(prose.term("pp_state", state), ""),
            _rank_native(mining.acquisition_range_ly[state], "g"),
        )
        for state in mining.acquisition_source_states
        if state in mining.acquisition_range_ly
    ]
    where = (
        prose.text(N_("un système de ta puissance, {0}"), _rank_native(_joined(prose.text(N_(" ou ")), ranges), ""))
        if ranges
        else prose.text(N_("un système d'appui de ta puissance"))
    )
    return prose.term_text(
        N_(
            "En acquisition dans un système inoccupé, vends ici le minerai extrait dans {0}. Les guides "
            "décrivent cette règle. Une vente depuis un appui Consolidé a été observée. La portée "
            "maximale reste à vérifier. Aucun mérite n’est attendu pour le minerai extrait ici, ce qui "
            "reste à mesurer. Emerit chiffre la boucle depuis l’appui."
        ),
        N_(
            "Dans ce système {1}, la règle de {2} demande de vendre ici le minerai extrait dans {0}. Les "
            "guides décrivent cette règle. Une vente depuis un appui {3} a été observée. La portée "
            "maximale reste à vérifier. Aucun mérite n’est attendu pour le minerai extrait ici, ce qui "
            "reste à mesurer. Emerit chiffre la boucle depuis l’appui."
        ),
        _rank_native(where, ""),
        bindings=(("pp_state", "Unoccupied"), ("effect", "acquisition"), ("pp_state", "Fortified")),
    )


def _ly(value: Any) -> str:
    return f"{float(value):.1f}".replace(".", ",")


def acquisition_source_text(source: Mapping[str, Any], lang: str | None = None) -> str:
    """Describe the selected acquisition support system, its sale destination and the scored alternatives. Use the
    requested game-term language.
    """
    head = prose.text(
        N_("minerai d'appui retenu : {0} ({1}, {2} AL), vendu ici"),
        _rank_native(source.get("name") or "?", ""),
        _rank_native(prose.term("pp_state", source.get("state"), lang), ""),
        _rank_native(_ly(source.get("distance_ly") or 0), ""),
    )
    others = [
        prose.add(
            prose.text(
                N_("{0} ({1}, {2} AL)"),
                _rank_native(entry.get("name") or "?", ""),
                _rank_native(prose.term("pp_state", entry.get("state"), lang), ""),
                _rank_native(_ly(entry.get("distance_ly") or 0), ""),
            ),
            prose.text(
                N_(" ≈ {0} mérites/h ({1})"),
                _rank_native(scoring.fmt_merits(entry["merits_per_hour"]), ""),
                _rank_native(entry.get("confidence") or "?", ""),
            )
            if entry.get("merits_per_hour") is not None
            else prose.text(N_(" sans score")),
        )
        for entry in source.get("others") or []
    ]
    return prose.add(
        head, prose.text(N_(" ; autres appuis : {0}"), _rank_native(_joined(", ", others), "")) if others else ""
    )


def activity_blocks(candidate: Candidate, rules: GameRules) -> dict[str, tuple[str, str]]:
    """Activités qui paient d'ordinaire dans ce type de cible mais rien ici : clé -> (motif, ce qui l'annule)."""
    blocks: dict[str, tuple[str, str]] = {}
    mining = rules.activities.get(MINING_ACTIVITY)
    effect, power = candidate.pp_activity, candidate.controlling_power
    if (
        mining is not None
        and mining.key == MINING_ACTIVITY
        and effect not in mining.targets
        and mining.target_rule_field(effect, power) is not None
        and not mining.pays(effect, power)
    ):
        blocks[MINING_ACTIVITY] = (
            MINING_TARGET_BLOCK,
            prose.text(N_("La règle ne prévoit pas de mérites pour cette activité dans cet état Powerplay.")),
        )
    if (candidate.evidence or {}).get("carrier_blocks"):
        owner = (
            prose.text(N_(" {0}"), _rank_native(of_name(candidate.controlling_power), ""))
            if candidate.controlling_power
            else ""
        )
        for key, activity in rules.activities.items():
            if activity.pays(candidate.pp_activity, candidate.controlling_power) and not (
                activity.works_with_stronghold_carrier
            ):
                blocks[key] = (
                    CARRIER_BLOCK,
                    prose.text(
                        N_("⊘ le {0}{1} l'annule ici"), _rank_native(carrier_word(), ""), _rank_native(owner, "")
                    ),
                )
    if candidate.pp_activity == "acquisition" and not (candidate.evidence or {}).get("acquisition_source"):
        # le minerai d'ici ne paie rien ; sans appui à portée dont un anneau donne ce que la cible achète, rien à miner
        blocks.setdefault(
            MINING_ACTIVITY,
            (
                ACQUISITION_MINING_BLOCK,
                _candidate_text((candidate.evidence or {}).get("acquisition_block") or "")
                or prose.term_text(
                    N_("⊘ en acquisition, le minerai extrait ici ne paie rien : il doit venir d'un système d'appui"),
                    N_("⊘ en {0}, le minerai extrait ici ne paie rien : il doit venir d'un système d'appui"),
                    bindings=(("effect", "acquisition"),),
                ),
            ),
        )
    if (candidate.evidence or {}).get("laser_hotspot_absent"):
        blocks.setdefault(
            MINING_ACTIVITY,
            ("laser_hotspot_absent", prose.text(N_("aucun hotspot compatible sur les anneaux cartographiés"))),
        )
    return blocks


def mining_block(c: Mapping[str, Any]) -> str | None:
    """Le motif qui annule le minage ici (carrier, acquisition), d'après les activités déjà chiffrées ; None sinon."""
    for score in c.get("activity_scores") or []:
        if str(score.get("key") or "") == MINING_ACTIVITY and score.get("blocked"):
            return _candidate_text(score.get("detail") or score["blocked"])
    return None


def mining_stop_text(reason: str, *, lang: Lang | None = None) -> str:
    """Wrap the received reason without translating its opaque contents."""
    template = N_("minage sans mérite ici ({0})")
    return (template if lang is None else lang.tr(template)).format(reason.removeprefix("⊘ "))


_UNSPECIFIED_MINING_RATE = object()


def mining_receipt_reference_rate(activities: Sequence[Mapping[str, Any]] | None, merit: Mapping[str, Any]) -> Any:
    """Use the mining activity's rate, not the selected system score, after reranking."""
    mining = [activity for activity in activities or [] if activity.get("key") == MINING_ACTIVITY]
    if len(mining) == 1:
        return mining[0].get("merits_per_hour")
    if len(mining) > 1:
        return object()  # ambiguous inputs never match a serialized number
    return merit.get("merits_per_hour")


def _mining_receipt_is_well_formed(
    evidence: Mapping[str, Any],
    expected_rate: Any = _UNSPECIFIED_MINING_RATE,
    *,
    allow_partial: bool = False,
    allow_oversized: bool = False,
) -> bool:
    """Screen an owner-bound receipt without authenticating arbitrary JSON."""
    if "mining_basket_receipt" not in evidence:
        return True
    receipt = evidence["mining_basket_receipt"]
    if not isinstance(receipt, Mapping) or type(receipt.get("version")) is not int or receipt.get("version") != 1:
        return False
    details_missing = receipt.get("state") == "unlinked" and receipt.get("reason") == "details_missing"
    rate = receipt.get("score_merits_per_hour")
    if rate is None and not details_missing and "score_merits_per_hour" not in receipt:
        return False
    if rate is not None and not _finite_basket_number(rate):
        return False
    if (
        expected_rate is not _UNSPECIFIED_MINING_RATE
        and (not details_missing or rate is not None)
        and (type(rate) is not type(expected_rate) or rate != expected_rate)
    ):
        return False
    state, branch = receipt.get("state"), receipt.get("branch")
    if type(state) is not str or type(branch) is not str:
        return False
    if details_missing:
        per_ton = receipt.get("score_merits_per_ton")
        if branch not in {"historical", "ratio", "single_price"} or (
            per_ton is not None and not _finite_basket_number(per_ton)
        ):
            return False
        ratio = receipt.get("ratio_proof")
        if branch == "ratio" and isinstance(ratio, Mapping):
            value, samples, minimum = ratio.get("value"), ratio.get("samples"), ratio.get("minimum")
            if value is not None and not _finite_basket_number(value):
                return False
            if samples is not None and (type(samples) is not int or samples < 0):
                return False
            if minimum is not None and (type(minimum) is not int or minimum < 0):
                return False
            if type(samples) is int and type(minimum) is int and samples < minimum:
                return False
        rows = receipt.get("rows")
        recorded_total, recorded_valued = receipt.get("total_tons"), receipt.get("valued_tons")
        if recorded_total is not None and (type(recorded_total) is not int or recorded_total <= 0):
            return False
        if recorded_valued is not None and (type(recorded_valued) is not int or recorded_valued < 0):
            return False
        if branch == "historical" and recorded_valued == 0:
            return False
        if recorded_total is not None and recorded_valued is not None and recorded_valued > recorded_total:
            return False
        if rows is not None:
            if not isinstance(rows, list) or (len(rows) > _BASKET_RECEIPT_MAX_ROWS and not allow_oversized):
                return False
            seen: set[str] = set()
            total = valued = 0
            complete = True
            for row in rows:
                if not isinstance(row, Mapping):
                    return False
                commodity, tons, is_valued = row.get("commodity"), row.get("tons"), row.get("valued")
                option = row.get("option")
                if isinstance(commodity, str):
                    if commodity in seen:
                        return False
                    seen.add(commodity)
                    if isinstance(option, Mapping) and option.get("commodity") not in (None, commodity):
                        return False
                else:
                    complete = False
                if type(tons) is int and tons > 0:
                    total += tons
                    if is_valued is True:
                        valued += tons
                else:
                    complete = False
                    if tons is not None and (type(tons) is not int or tons <= 0):
                        return False
                if type(is_valued) is not bool:
                    complete = False
                elif not is_valued and option is not None:
                    return False
                elif is_valued and isinstance(option, Mapping) and option.get("usable") is False:
                    return False
            if (recorded_total is not None and total > recorded_total) or (
                recorded_valued is not None and valued > recorded_valued
            ):
                return False
            if complete and (
                (receipt.get("total_tons") is not None and receipt["total_tons"] != total)
                or (receipt.get("valued_tons") is not None and receipt["valued_tons"] != valued)
            ):
                return False
        return True
    if type(receipt.get("source_address")) is not int or receipt["source_address"] <= 0:
        return False
    scope = receipt.get("summary_scope")
    if type(scope) is not str or scope not in {"commodity", "family", "system"}:
        return False
    if not _valid_basket_option(receipt.get("selected")) or not _finite_basket_number(
        receipt.get("score_merits_per_ton")
    ):
        return False
    if state == "not_historical" and branch == "single_price":
        return True
    if state == "not_historical" and branch == "ratio":
        ratio = receipt.get("ratio_proof")
        return (
            isinstance(ratio, Mapping)
            and _finite_basket_number(ratio.get("value"))
            and type(ratio.get("samples")) is int
            and type(ratio.get("minimum")) is int
            and ratio["samples"] >= ratio["minimum"] >= 0
        )
    if branch != "historical" or (state != "complete" and not (allow_partial and state == "partial")):
        return False
    rows = receipt.get("rows")
    total = receipt.get("total_tons")
    if not isinstance(rows, list) or not rows or len(rows) > _BASKET_RECEIPT_MAX_ROWS:
        return False
    if (
        type(total) is not int
        or total <= 0
        or type(receipt.get("valued_tons")) is not int
        or receipt["valued_tons"] <= 0
        or receipt["valued_tons"] > total
        or (state == "complete" and receipt["valued_tons"] != total)
        or (state == "partial" and receipt["valued_tons"] >= total)
    ):
        return False
    seen: set[str] = set()
    count = 0
    valued_count = 0
    for row in rows:
        if not isinstance(row, Mapping) or type(row.get("valued")) is not bool:
            return False
        if row["valued"]:
            if not _valid_basket_option(row.get("option")):
                return False
        elif row.get("option") is not None:
            return False
        commodity, tons = row.get("commodity"), row.get("tons")
        if not isinstance(commodity, str) or not commodity or commodity in seen or type(tons) is not int or tons <= 0:
            return False
        if row["valued"] and row["option"].get("commodity") != commodity:
            return False
        seen.add(commodity)
        count += tons
        if row["valued"]:
            valued_count += tons
    return count == total and valued_count == receipt["valued_tons"]


def _mining_receipt_admits_decision(evidence: Mapping[str, Any], expected_rate: Any = _UNSPECIFIED_MINING_RATE) -> bool:
    """Compare coherent estimates, including partially valued historical baskets."""
    return _mining_receipt_is_well_formed(evidence, expected_rate, allow_partial=True)


def _finite_basket_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _valid_basket_option(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and type(value.get("market_id")) is int
        and value["market_id"] > 0
        and isinstance(value.get("commodity"), str)
        and bool(value["commodity"])
        and isinstance(value.get("station"), str)
        and bool(value["station"])
        and value.get("usable") is True
        and _finite_basket_number(value.get("merits_per_ton"))
    )


def mining_decision_available(activity: Mapping[str, Any]) -> bool:
    """Keep legacy activities usable without admitting a new explicit refusal."""
    if activity.get("key") != "sell_mined_resources" or "decision_state" not in activity:
        return True
    return activity.get("decision_state") == "admitted"


def _all_activity_scores(
    candidate: Candidate,
    rules: GameRules,
    calibration: scoring.Calibration,
    *,
    address: int | None,
    mining: scoring.MeritScore | None,
    loop: tuple[power_loops.LoopContext, power_loops.Target] | None = None,
    merit_bonus: float = 0.0,
    in_conflict: bool = False,
    flood_loop: tuple[power_loops.LoopContext, power_loops.Target] | None = None,
    cargo_lines: Sequence[power_loops.LoopLine] | None = None,
) -> list[ActivityScore]:
    """Ce que chaque activité chiffrable rapporterait ici, cochée ou non.

    Tout est calculé d'un coup, même ce qui n'est pas coché : cocher une case ne demande alors qu'un nouveau
    classement des lignes déjà en base, instantané, au lieu d'une heure de calcul de toute la table. `loop` : de quoi
    chiffrer les boucles de puissance (transport, marché inondé, boucle combinée), absent sans position ni contexte ;
    `merit_bonus` : l'avantage d'escadron sur les mérites qui vaut ici (la loi des primes en est débarrassée, D195) ;
    `in_conflict` : le système inoccupé est en conflit d'acquisition (`loops.in_conflict`)."""
    scores: list[ActivityScore] = []
    if mining is not None:
        scores.append(
            ActivityScore(
                "sell_mined_resources",
                prose.term("activity", "sell_mined_resources"),
                candidate.merits_per_hour_est,
                mining.confidence,
                prose.text(N_("estimation du minage : débit, valeur de la tonne, pénalités")),
                decision_state=None
                if _mining_receipt_admits_decision(candidate.evidence, candidate.merits_per_hour_est)
                else "unavailable",
            )
        )
    bounty = bounty_score(candidate, rules, calibration, address=address, merit_bonus=merit_bonus)
    if bounty is not None:
        scores.append(bounty)
    for key, kind in sorted(ACTION_ACTIVITIES.items()):
        score = action_score(
            candidate, rules, calibration, key=key, kind=kind, address=address, in_conflict=in_conflict
        )
        if score is not None:
            scores.append(score)
    kills = power_kill_score(candidate, rules, calibration, address=address)
    if kills is not None:
        scores.append(kills)
    if cargo_lines is None and loop is not None:
        context, target = loop
        cargo_lines = power_loops.loop_lines(
            target,
            context,
            rules,
            calibration,
            flood_context=flood_loop[0] if flood_loop is not None else None,
            flood_target=flood_loop[1] if flood_loop is not None else None,
        )
    if cargo_lines:
        scores.extend(
            ActivityScore(
                line.key,
                line.label,
                line.merits_per_hour,
                line.confidence,
                line.detail,
                blocked=line.blocked,
                parts=line.parts,
                source=line.source,
                market_selections=line.market_selections,
                plan=line.plan,
            )
            for line in cargo_lines
        )
    # ce qui annule une activité ici la met à zéro, ligne par ligne, et le dit : le système n'est plus écarté en bloc ;
    # une ligne combinée tombe avec la première de ses parties qui est annulée
    blocks = activity_blocks(candidate, rules)

    def block_of(score: ActivityScore) -> tuple[str, str] | None:
        return blocks.get(score.key) or next((blocks[part] for part in score.parts if part in blocks), None)

    scores = [
        replace(score, merits_per_hour=None, confidence=None, detail=block[1], blocked=block[0])
        if (block := block_of(score)) is not None
        else score
        for score in scores
    ]
    # chez la faction suivie, ce qui la toucherait est écarté sans être annulé : le rendement reste lisible, le motif
    # passe devant d'où vient le chiffre (décision 6)
    avoided = followed_avoided(candidate, rules)
    scores = [
        replace(
            score,
            avoided=FOLLOWED_FACTION_AVOID,
            detail=prose.add(
                avoided[score.key], prose.text(N_(" ; {0}"), _rank_native(score.detail, "")) if score.detail else ""
            ),
        )
        if score.key in avoided and not score.blocked
        else score
        for score in scores
    ]
    # gardée chez elle, toujours avec l'avertissement (les agents de puissance) : il passe devant d'où vient le chiffre
    if prose.is_structured():
        candidate.evidence["activity_display"] = {
            score.key: {"body": score.detail, "warning": None} for score in scores
        }
    for index, score in enumerate(scores):
        if score.blocked or score.avoided:
            continue
        warning = followed_warning(
            candidate.evidence, candidate.pp_activity, candidate.controlling_power, rules, score.key
        )
        if warning:
            if prose.is_structured() and type(warning) is Msg:
                candidate.evidence["activity_display"][score.key]["warning"] = prose.owned(warning)
                held = dict(warning.named)
                scores[index] = replace(
                    score, detail=prose.owned(jurisdiction_detail_msg(held["faction"], held.get("power"), score.detail))
                )
            else:
                lead = warning.removesuffix(".") if score.detail else warning
                scores[index] = replace(
                    score,
                    detail=prose.add(
                        lead, prose.text(N_(" ; {0}"), _rank_native(score.detail, "")) if score.detail else ""
                    ),
                )
    scores.sort(key=lambda s: (s.merits_per_hour is not None, s.merits_per_hour or 0.0), reverse=True)
    return scores


def _ticked(score: Mapping[str, Any], activities: Iterable[str]) -> bool:
    """La ligne compte-t-elle avec ces cases ? Sa clé cochée ; pour une ligne combinée, toutes ses parties cochées."""
    chosen = set(activities)
    parts = [str(part) for part in score.get("parts") or ()]
    if parts:
        return all(part in chosen for part in parts)
    return str(score.get("key") or "") in chosen


def is_chosen(score: Mapping[str, Any], ticked: Sequence[str] | None) -> bool:
    """Cette activité est-elle cochée ? Une ligne sans liste de cases est d'avant : tout y compte. Une ligne combinée
    l'est quand toutes ses parties le sont."""
    return not ticked or _ticked(score, ticked)


def activity_label(score: Mapping[str, Any], lang: str | None = None, *, short: bool = False) -> str:
    """Le nom d'une activité chiffrée (une ligne de `activity_scores`), d'après sa clé, dans les termes de `lang`
    (None : ceux de l'affichage, et non ceux du classement qui l'a rangée) ; le libellé rangé pour une clé inconnue."""
    key = score.get("key")
    if terms.canonical("activity", key) is not None:
        return prose.term("activity", key, lang, short=short)
    return _candidate_text(score.get("label") or key or "?")


def tick_suffix(
    score: Mapping[str, Any],
    ticked: Sequence[str] | None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    part_text: Callable[[str], str] | None = None,
) -> str:
    """Ce qu'il faut cocher pour que la ligne compte, après son libellé : « (non cochée) » ; pour une ligne combinée,
    les cases qui lui manquent, du nom qu'elles portent dans l'écran Destinations (« (coche aussi marché inondé) ») ;
    rien quand elle compte."""
    if is_chosen(score, ticked):
        return ""
    translate = lang.tr if lang is not None else tr
    parts = [str(part) for part in score.get("parts") or ()]
    if not parts:
        return f" ({translate(N_('non cochée'))})"
    chosen = set(ticked or ())
    missing = [
        part_text(part)
        if lang is not None and part_text is not None
        else terms.term("activity", part, terms_code, short=True)
        for part in parts
        if part not in chosen
    ]
    words = (
        missing[0] if len(missing) == 1 else translate(N_("{0} et {1}")).format(", ".join(missing[:-1]), missing[-1])
    )
    if len(missing) < len(parts):
        return f" ({translate(N_('coche aussi {0}')).format(words)})"
    return f" ({translate(N_('coche {0}')).format(words)})"


def choose_activity(activity_scores: Sequence[Mapping[str, Any]], activities: frozenset[str]) -> dict[str, Any] | None:
    """La meilleure activité COCHÉE parmi des scores déjà calculés, ou None si aucune ne paie ici ; une activité
    annulée ici (`blocked`) ou écartée par la règle de la faction suivie (`avoided`) n'est jamais retenue."""
    chosen = [
        dict(score)
        for score in activity_scores
        if _ticked(score, activities)
        and not score.get("blocked")
        and not score.get("avoided")
        and mining_decision_available(score)
    ]
    chosen.sort(key=lambda s: (s.get("merits_per_hour") is not None, s.get("merits_per_hour") or 0.0), reverse=True)
    return chosen[0] if chosen else None


def _rank_activities(
    candidate: Candidate,
    rules: GameRules,
    calibration: scoring.Calibration,
    *,
    address: int | None,
    activities: frozenset[str],
    mining: scoring.MeritScore | None,
    loop: tuple[power_loops.LoopContext, power_loops.Target] | None = None,
    merit_bonus: float = 0.0,
    in_conflict: bool = False,
    flood_loop: tuple[power_loops.LoopContext, power_loops.Target] | None = None,
    cargo_lines: Sequence[power_loops.LoopLine] | None = None,
) -> None:
    """Chiffre toutes les activités ici, puis retient la meilleure de celles qui sont cochées.

    Le minage garde sa chaîne complète (c'est elle qui porte le prix du jour, le panier et les pénalités) ; les
    autres activités ont leur propre estimation. Le score du candidat devient celui de la meilleure cochée :
    une seule ligne par système, et la colonne « Faire » dit laquelle."""
    scores = _all_activity_scores(
        candidate,
        rules,
        calibration,
        address=address,
        mining=mining,
        loop=loop,
        merit_bonus=merit_bonus,
        in_conflict=in_conflict,
        flood_loop=flood_loop,
        cargo_lines=cargo_lines,
    )
    candidate.activity_scores = [score.as_dict() for score in scores]
    apply_activity_choice(candidate, activities)
    blocked = mining_block({"activity_scores": candidate.activity_scores})
    if blocked:
        # le minage ne paie rien ici : ni score ni mérites par tonne, la chaîne reste lisible avec son motif
        candidate.evidence["best_merits_per_ton"] = None
        if candidate.merit_score is not None:
            candidate.merit_score["merits_per_hour"] = None
            candidate.merit_score["merits_per_hour_mining"] = None
            factor = candidate.merit_score.get("merits_per_ton")
            if isinstance(factor, dict):
                candidate.merit_score["merits_per_ton"] = {**factor, "value": None, "source": None, "detail": ""}
            prior_notes = list(candidate.merit_score.get("notes") or [])
            candidate.merit_score["notes"] = [*prior_notes, blocked]
            receipt = candidate.evidence.get("mining_basket_receipt")
            proof = receipt.get("loop_note") if isinstance(receipt, Mapping) else None
            guard = receipt.get("notes_guard") if isinstance(receipt, Mapping) else None
            updated = dict(receipt) if isinstance(receipt, Mapping) else None
            if isinstance(proof, Mapping) and type(proof.get("count")) is int and proof["count"] == len(prior_notes):
                index = proof.get("index")
                if "index" in proof and (index is None or (type(index) is int and 0 <= index < len(prior_notes))):
                    updated["loop_note"] = {"index": index, "count": len(prior_notes) + 1}
            if (
                updated is not None
                and isinstance(guard, Mapping)
                and guard.get("sale_claim_absent") is True
                and type(guard.get("count")) is int
                and guard["count"] == len(prior_notes)
            ):
                updated["notes_guard"] = {"sale_claim_absent": True, "count": len(prior_notes) + 1}
            if updated is not None:
                bounded = _bounded_basket_receipt(updated)
                if bounded.get("reason") in {"receipt_limit", "receipt_invalid"}:
                    updated.pop("loop_note", None)
                    updated.pop("notes_guard", None)
                candidate.evidence["mining_basket_receipt"] = updated
    if scores and all(score.blocked for score in scores):
        # plus rien ne paie ici : le carrier ou le périmètre écarte alors le système, avec sa cause
        if (candidate.evidence or {}).get("carrier_blocks"):
            _exclude(
                candidate,
                prose.text(
                    N_("{0}, et aucune n'est possible ici"),
                    _rank_native(carrier_text(rules, candidate.controlling_power)),
                ),
            )
        elif candidate.pp_activity == "acquisition":
            _exclude(
                candidate,
                prose.term_text(
                    N_("système inoccupé : aucune activité chiffrée par Emerit n'y paie"),
                    N_("système {0} : aucune activité chiffrée par Emerit n'y paie"),
                    bindings=(("pp_state", "Unoccupied"),),
                ),
            )


_MINING_CHOICE_EXCLUSIONS = {
    "laser_hotspot_absent": "laser_choice_exclusion",
    MINING_TARGET_BLOCK: "target_choice_exclusion",
}
_CHOICE_REASONS = {"no_activity", "estimate_unavailable", *_MINING_CHOICE_EXCLUSIONS.values()}


def _mining_choice_exclusion(scores: Sequence[Mapping[str, Any]], activities: frozenset[str]) -> tuple[str, Any] | None:
    """Preserve independent activities when a mining target or its surveyed hotspot is impossible."""
    if MINING_ACTIVITY in activities:
        for score in scores:
            if score.get("key") == MINING_ACTIVITY and score.get("detail"):
                blocked = score.get("blocked")
                if blocked == MINING_TARGET_BLOCK and len(activities) != 1:
                    return None
                if blocked in _MINING_CHOICE_EXCLUSIONS:
                    return _MINING_CHOICE_EXCLUSIONS[blocked], score["detail"]
    return None


def apply_activity_choice(candidate: Candidate, activities: frozenset[str]) -> None:
    """Retient la meilleure activité cochée parmi celles déjà chiffrées.

    Les cases cochées sont notées une fois pour toute la ligne (`chosen_activities`) : l'affichage sait ainsi
    distinguer ce qui compte de ce qui n'est là que pour dire ce qu'il vaudrait, et un reclassement n'a qu'un
    champ à réécrire au lieu d'un drapeau par activité."""
    if len(candidate.reason_points) == len(candidate.reasons):
        if (
            candidate.status == "exclu"
            and "exclusion" not in candidate.evidence
            and any(point.get("kind") in _MINING_CHOICE_EXCLUSIONS.values() for point in candidate.reason_points)
        ):
            checks = checklist_for(candidate.evidence, activities)
            candidate.status = _status_for_checks(candidate.checklist if checks is None else checks)
        kept = [
            (reason, point)
            for reason, point in zip(candidate.reasons, candidate.reason_points, strict=True)
            if point.get("kind") not in _CHOICE_REASONS
        ]
        candidate.reasons = [reason for reason, _point in kept]
        candidate.reason_points = [point for _reason, point in kept]
    candidate.chosen_activities = sorted(activities)
    best = choose_activity(candidate.activity_scores or [], activities)
    candidate.best_activity = str(best["key"]) if best else None
    if "activity_ships" in candidate.evidence:
        candidate.evidence["best_ship_sort"] = _ship_sort_value(
            candidate.evidence["activity_ships"].get(candidate.best_activity)
        )
    candidate.best_activity_label = _candidate_text(best["label"]) if best else None
    # le score du candidat est celui de la meilleure activité COCHÉE : décocher le minage doit effacer le sien,
    # pas le laisser classer les systèmes (relevé par l'utilisateur le 22/09/2026)
    candidate.merits_per_hour_est = best.get("merits_per_hour") if best else None
    candidate.score_confidence = best.get("confidence") if best else None
    if best is None:
        excluded = _mining_choice_exclusion(candidate.activity_scores or [], activities)
        if excluded and candidate.status != "exclu":
            # Keep the immutable activities intact so changing the selection can
            # restore this system without revoking a separate system exclusion.
            candidate.status = "exclu"
            kind, reason = excluded
            candidate.add_reason(reason, kind=kind, first=True)
            return
        mining_unavailable = any(
            _ticked(score, activities) and not mining_decision_available(score)
            for score in candidate.activity_scores or []
        )
        if mining_unavailable:
            candidate.add_reason(prose.text(MINING_UNAVAILABLE_REASON), kind="estimate_unavailable")
        else:
            candidate.add_reason(prose.text(NO_ACTIVITY_REASON), kind="no_activity")


def bounty_score(
    candidate: Candidate,
    rules: GameRules,
    calibration: scoring.Calibration,
    *,
    address: int | None,
    merit_bonus: float = 0.0,
) -> ActivityScore | None:
    """Mérites par heure de la chasse aux primes ici, ou None si elle n'y paie pas.

    Les mérites d'une prime tombent à la destruction et suivent le montant de la prime : le score est donc ton
    débit de crédits par heure divisé par les crédits qu'il faut pour un mérite, × (1 + `merit_bonus`), l'avantage
    d'escadron qui vaut ici. Ce taux, avant l'avantage d'escadron (D195), est mesuré par système et par effet quand
    tu y as chassé dans l'effet d'aujourd'hui (il porte l'éthos, le malus de renforcement et les modificateurs que le
    jeu n'affiche pas), sinon c'est la médiane de tes chasses du même effet, sinon le taux de cet effet du fichier de
    règles (2 604,5 cr par mérite en acquisition, 5 008 en renforcement), sinon celui d'une cible neutre ramené au
    bonus, à la vulnérabilité et aux pénalités d'ici. La classe du RES n'entre pas encore dans le débit : rien ne la
    mesure pour l'instant."""
    activity = rules.activities.get("bounty_hunting")
    if activity is None or not activity.pays(candidate.pp_activity, candidate.controlling_power):
        return None
    target = candidate.pp_activity or ""
    here = (int(address), target) if address is not None else None
    samples = calibration.bounty_samples.get(here, 0) if here is not None else 0
    # il faut un endroit où chasser. Un RES relevé, d'abord ; à défaut une balise de navigation, que tout
    # système habité possède et dont la version endommagée attire les pirates (relevé par l'utilisateur le
    # 22/09/2026) ; à défaut la preuve que tu y as déjà touché des primes, le journal ne disant pas où.
    # le terrain : le meilleur RES relevé du système, à défaut sa balise de navigation (tout système
    # habité en a une), à défaut la preuve que tu y as déjà chassé. Chacun a son débit mesuré.
    site = (
        candidate.system_res_level
        or candidate.evidence.get("navigation_beacon")
        or ("nav_beacon" if candidate.population else "")
    )
    if not site and not samples:
        return None
    ground = ground_text(site) if site else prose.text(N_("tes primes d'ici"))
    per_hour = calibration.bounty_speed_by_site.get(site)
    site_samples = calibration.bounty_site_samples.get(site, 0)
    if per_hour and site_samples:
        if prose.is_structured():
            ground = prose.add(
                ground,
                prose.plural_text(
                    Nn_(" ({0} chasse(s) mesurée(s) sur ce terrain)", " ({0} chasse(s) mesurée(s) sur ce terrain)"),
                    prose.count_ref(0),
                    _rank_native(site_samples, ""),
                ),
            )
        else:
            ground += prose.plural_text(
                Nn_(" ({0} chasse(s) mesurée(s) sur ce terrain)", " ({0} chasse(s) mesurée(s) sur ce terrain)"),
                prose.count_ref(0),
                _rank_native(site_samples, ""),
            )
    else:  # jamais chassé sur ce terrain : la médiane de toutes tes chasses, à confirmer ici
        per_hour = calibration.bounty_credits_per_hour
        if prose.is_structured():
            ground = prose.add(ground, prose.text(N_(" (débit de l'ensemble de tes chasses, pas de ce terrain)")))
        else:
            ground += prose.text(N_(" (débit de l'ensemble de tes chasses, pas de ce terrain)"))
    if not per_hour:
        return ActivityScore(
            activity.key,
            _activity_name(activity),
            None,
            None,
            prose.text(N_("aucune chasse mesurée : ton débit de crédits par heure reste inconnu")),
        )
    rate_source = "measured"
    if here is not None and samples >= rules.score.min_samples:
        rate, source, confidence = (
            calibration.bounty_rates[here],
            prose.plural_text(
                Nn_("mesuré ici sur {0} prime(s)", "mesuré ici sur {0} prime(s)"),
                prose.count_ref(0),
                _rank_native(samples, ""),
            ),
            "A",
        )
    elif calibration.bounty_target_samples.get(target, 0) >= rules.score.min_samples:
        rate = calibration.bounty_rate_by_target[target]
        word = effect_text(target)
        source = prose.plural_text(
            Nn_("médiane de tes {0} prime(s) en {1}", "médiane de tes {0} prime(s) en {1}"),
            prose.count_ref(0),
            _rank_native(calibration.bounty_target_samples[target], ""),
            _rank_native(word, ""),
        )
        confidence = "B"
    elif activity.rate_for(target):
        rate_source = "rules"
        # le taux mesuré de cet effet, bonus de l'effet compris : il se prend tel quel
        rate, source, confidence = float(activity.rate_for(target) or 0.0), prose.text(N_("fichier de règles")), "C"
    elif activity.rate:
        rate_source = "rules"
        # le taux du fichier de règles est celui de l'ACQUISITION, mesuré sans bonus ni pénalité : ailleurs, il
        # faut lui appliquer ce que le jeu ajoute — bonus d'activité, vulnérabilité de la cible à cette
        # activité-là, pénalités du système. Un taux mesuré, lui, les porte déjà : on n'y touche pas.
        rate, source, confidence = float(activity.rate), prose.text(N_("fichier de règles")), "C"
        modifier = 1.0 + float(candidate.bonus or 0.0)
        parts = []
        if candidate.bonus:
            parts.append(
                prose.text(
                    N_("{0} {1}"), _rank_native(effect_text(target), ""), _rank_native(float(candidate.bonus), "+.0%")
                )
            )
        if target == "undermining":
            vulnerability = rules.vulnerability(candidate.controlling_power, activity.key)
            if vulnerability != 1.0:
                modifier *= vulnerability
                parts.append(
                    prose.legacy_decimal_replace(
                        prose.text(
                            N_("{0} vulnérable ×{1}"),
                            _rank_native(candidate.controlling_power, ""),
                            _rank_native(vulnerability, "g"),
                        ),
                        ".",
                        ",",
                    )
                )
            penalty = ((candidate.merit_score or {}).get("penalty") or {}).get("value")
            if penalty:
                modifier *= float(penalty)
                parts.append(
                    prose.legacy_decimal_replace(
                        prose.text(N_("pénalités ×{0}"), _rank_native(float(penalty), "g")), ".", ","
                    )
                )
        if modifier > 0 and modifier != 1.0:
            rate /= modifier
            if prose.is_structured():
                source = prose.add(
                    source, prose.text(N_(" ajusté à ce système ({0})"), _rank_native(_joined(", ", parts)))
                )
            else:
                source += prose.text(N_(" ajusté à ce système ({0})"), _rank_native(_joined(", ", parts)))
    else:
        return ActivityScore(
            activity.key, _activity_name(activity), None, None, prose.text(N_("taux des primes non mesuré"))
        )
    detail = prose.text(
        N_("{0} ; {1} cr/h de primes, {2} cr par mérite ({3})"),
        _rank_native(ground, ""),
        _rank_native(scoring.fmt_merits(per_hour), ""),
        _rank_native(scoring.fmt_merits(rate), ""),
        _rank_native(source, ""),
    )
    multiplier = 1.0 + max(0.0, merit_bonus)
    if merit_bonus > 0:
        # la loi : floor((1 + avantage) × floor(crédits ÷ R)), le taux est celui d'avant l'avantage
        if prose.is_structured():
            detail = prose.add(detail, prose.text(N_(", avantage d'escadron {0}"), _rank_native(merit_bonus, "+.0%")))
        else:
            detail += prose.text(N_(", avantage d'escadron {0}"), _rank_native(merit_bonus, "+.0%"))
    return ActivityScore(
        activity.key,
        _activity_name(activity),
        round(per_hour / rate * multiplier, 1),
        confidence,
        detail,
        source=rate_source,
    )


# activités dont le rendement se compte à l'action : clé du catalogue -> genre mesuré dans `handins`
ACTION_ACTIVITIES = {
    "holoscreen_hacking": "holoscreen",
    "commit_crimes": "crime_kill",
    "scan_datalinks": "datalink_scan",
    "scan_ships_wakes": "ship_scan",
}
# ce que le système doit avoir pour qu'une action y soit possible, quand Emerit sait le voir
NEED_CHECKS = {
    "orbital_port": lambda c: c.orbital_port,
    "megaship": lambda c: c.megaship,
    "res": lambda c: bool(c.system_res_level),
    "market": lambda c: bool(c.best_station),
    "station": lambda c: bool(c.best_station) or c.orbital_port,
}


def _missing_need(candidate: Candidate, activity: Activity) -> str | None:
    """Ce qui manque ici pour cette activité, ou None si le système a tout ce qu'Emerit sait vérifier."""
    for need in activity.needs:
        check = NEED_CHECKS.get(need)
        if check is not None and not check(candidate):
            return need
    return None


def action_score(
    candidate: Candidate,
    rules: GameRules,
    calibration: scoring.Calibration,
    *,
    key: str,
    kind: str,
    address: int | None = None,
    in_conflict: bool = False,
) -> ActivityScore | None:
    """Estimate hourly merits from the payout per action and the commander's action rate. System and Powerplay
    effect determine eligibility. Prefer local measurements from the current effect to the median for that
    target type. Only a matching local payout earns confidence A. Acquisition activities restricted to conflicts
    also require a conflict in this system.
    """
    activity = rules.activities.get(key)
    if activity is None or not activity.pays(candidate.pp_activity, candidate.controlling_power):
        return None
    missing = _missing_need(candidate, activity)
    if missing is not None:
        return None
    if not activity.needs and not (
        candidate.population or candidate.system_res_level or candidate.evidence.get("navigation_beacon")
    ):
        # une activité sans exigence de lieu (kills, scans) demande quand même du monde : sans population
        # ni RES relevé, il n'y a personne à scanner ni à abattre
        return None
    target = candidate.pp_activity or ""
    if target == "acquisition" and activity.acquisition_conflict_only and not in_conflict:
        return ActivityScore(
            key,
            _activity_name(activity),
            None,
            None,
            prose.plural_term_text(
                Nn_(
                    "⊘ en acquisition, cette activité ne paie que dans un système en "
                    "conflit (au moins {0} puissances au seuil de conflit, dont la tienne)",
                    "⊘ en acquisition, cette activité ne paie que dans un système en "
                    "conflit (au moins {0} puissances au seuil de conflit, dont la tienne)",
                ),
                Nn_(
                    "⊘ en {1}, cette activité ne paie que dans un système en conflit (au "
                    "moins {0} puissances au seuil de conflit, dont la tienne)",
                    "⊘ en {1}, cette activité ne paie que dans un système en conflit (au "
                    "moins {0} puissances au seuil de conflit, dont la tienne)",
                ),
                prose.count_ref(0),
                _rank_native(rules.control.conflict_min_powers, ""),
                bindings=(("effect", "acquisition"),),
            ),
            blocked=power_loops.CONFLICT_BLOCK,
        )
    here = (calibration.action_yield_by_system or {}).get((kind, int(address), target)) if address is not None else None
    measured = here or (calibration.action_yield or {}).get((kind, target))
    speed = (calibration.action_speed or {}).get(kind)
    if measured is None or speed is None:
        missing_word = prose.text(N_("ce que paie une action")) if measured is None else prose.text(N_("ta cadence"))
        detail = (
            prose.text(
                N_("ce que paie une action n'est pas encore mesuré")
                if measured is None
                else N_("ta cadence n'est pas encore mesurée")
            )
            if prose.is_structured()
            else f"{missing_word} n'est pas encore mesuré{'e' if measured is not None else ''}"
        )
        return ActivityScore(
            key,
            _activity_name(activity),
            None,
            None,
            detail,
        )
    per_action, actions, paid = measured
    per_hour, sessions = speed
    if per_action <= 0 or per_hour <= 0:
        return ActivityScore(
            key, _activity_name(activity), None, None, prose.text(N_("mesuré ici : cette activité n'y paie rien"))
        )
    word = prose.text(N_("ici")) if here is not None else prose.text(N_("en {0}"), _rank_native(effect_text(target)))
    args = (
        _rank_native(per_action, ".1f"),
        _rank_native(word),
        _rank_native(paid),
        _rank_native(actions),
        _rank_native(per_hour, "g"),
        _rank_native(sessions),
    )
    cases = (
        Ctx(
            "ranking.action-yield.count.ppp",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.spp",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.psp",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.ssp",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.pps",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.sps",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.pss",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
        Ctx(
            "ranking.action-yield.count.sss",
            "{0} mérites par action {1} ({2} payée(s) sur {3}) ; {4} actions à l'heure (médiane de tes {5} session(s))",
            *args,
        ),
    )
    detail = prose.legacy_decimal_replace(
        prose.counted_text(cases, (prose.count_ref(0), prose.count_ref(4), prose.count_ref(5)))
    )
    if here is None:
        # la valeur vient d'ailleurs : elle porte les pénalités des systèmes où elle a été mesurée, pas
        # celles d'ici. Les appliquer une seconde fois compterait double, ne rien dire tromperait.
        if prose.is_structured():
            detail = prose.add(
                detail, prose.text(N_(" ; pénalités de ce système non appliquées (la mesure vient d'ailleurs)"))
            )
        else:
            detail += prose.text(N_(" ; pénalités de ce système non appliquées (la mesure vient d'ailleurs)"))
    if here is not None and paid >= rules.score.min_samples:
        confidence = "A"
    else:
        confidence = "B" if paid >= rules.score.min_samples and sessions > 1 else "C"
    return ActivityScore(
        key, _activity_name(activity), round(per_action * per_hour, 1), confidence, detail, source="measured"
    )


def power_kill_score(
    candidate: Candidate,
    rules: GameRules,
    calibration: scoring.Calibration,
    *,
    address: int | None = None,
) -> ActivityScore | None:
    """Mérites par heure des kills de vaisseaux de puissance, ici.

    Leur prime en crédits n'explique rien : un agent paie l'unité du système × le poids de son rang, plus le
    crime en déstabilisation (`[powerplay.power_kills]`). L'estimation prend l'unité mesurée ICI si tu y as déjà chassé
    — seule à donner la confiance A, car elle va du simple au double d'un système à l'autre —, sinon la médiane de
    ce type de cible, la rapporte au rang moyen de tes cibles et la multiplie par ta cadence. Sans aucun rang
    connu, elle retombe sur la médiane des kills payés."""
    activity = rules.activities.get("power_kills")
    if activity is None or not activity.pays(candidate.pp_activity, candidate.controlling_power):
        return None
    if not candidate.population:
        return None  # les vaisseaux de puissance croisent là où il y a du monde
    target = candidate.pp_activity or ""
    speed = (calibration.action_speed or {}).get("power_kill")
    # l'unité mesurée ici dans l'effet d'aujourd'hui : celle de la sape ne dit rien de l'acquisition (D195)
    here = (calibration.power_kill_units_by_system or {}).get((int(address), target)) if address is not None else None
    modern = calibration.modern_kill_units
    if modern is not None and (None, target) in modern and (address, target) not in modern:
        here = None
    unit = here or (calibration.power_kill_units or {}).get(target)
    weight = calibration.power_kill_weight
    if speed is not None and unit is not None and weight is not None:
        return _ranked_kill_score(
            activity,
            rules,
            target,
            unit,
            weight,
            speed,
            local=here is not None,
            historical=modern is not None and (address if here else None, target) not in modern,
        )
    measured = (calibration.power_kill_merits or {}).get(target)
    if measured is None or speed is None:
        return ActivityScore(
            "power_kills",
            _activity_name(activity),
            None,
            None,
            prose.text(N_("pas encore mesuré en {0}"), _rank_native(effect_text(target))),
        )
    per_kill, kills = measured
    per_hour, sessions = speed
    detail = prose.legacy_decimal_replace(
        prose.counted_text(
            (
                lambda _rank_args: (
                    Ctx(
                        "ranking.e3-062.count.pppp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.sppp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.pspp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.sspp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.ppsp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.spsp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.pssp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.sssp",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.ppps",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.spps",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.psps",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.ssps",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.ppss",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.spss",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.psss",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                    Ctx(
                        "ranking.e3-062.count.ssss",
                        (
                            "{0} mérites par kill en {1} (médiane de tes {2} kill(s)) ; {3} kills "
                            "à l'heure (médiane de tes {4} session(s)) ; pénalités de ce système "
                            "non appliquées (la mesure vient d'ailleurs)"
                        ),
                        *_rank_args,
                    ),
                )
            )(
                (
                    _rank_native(per_kill, "g"),
                    _rank_native(effect_text(target), ""),
                    _rank_native(kills, ""),
                    _rank_native(per_hour, "g"),
                    _rank_native(sessions, ""),
                )
            ),
            (prose.count_ref(0), prose.count_ref(2), prose.count_ref(3), prose.count_ref(4)),
        ),
        ".",
        ",",
    )
    confidence = "B" if kills >= rules.score.min_samples and sessions > 1 else "C"
    if calibration.modern_kill_rewards is not None and target not in calibration.modern_kill_rewards:
        note = prose.text(N_(" · estimation issue des mesures antérieures à la version 4.5"))
        detail = prose.add(detail, note) if prose.is_structured() else detail + note
        confidence = "C"
    return ActivityScore(
        "power_kills", _activity_name(activity), round(per_kill * per_hour, 1), confidence, detail, source="measured"
    )


def _ranked_kill_score(
    activity: Activity,
    rules: GameRules,
    target: str,
    unit: tuple[float, int],
    weight: tuple[float, int],
    speed: tuple[float, int],
    *,
    local: bool,
    historical: bool = False,
    share: float = 0.0,
) -> ActivityScore:
    """Les kills de puissance chiffrés par la loi du rang : unité × (rang moyen de tes cibles + crime en
    déstabilisation)."""
    law = rules.power_kills
    per_kill = unit[0] * (weight[0] + share)
    per_hour, sessions = speed
    word = prose.text(N_("ici")) if local else prose.text(N_("en {0}"), _rank_native(effect_text(target)))
    ranks = _joined(
        ", ",
        (
            prose.text(
                N_("{0} {1}"),
                _rank_native(prose.term("combat_rank", rank), ""),
                _rank_native(unit[0] * (law.rank_weights[rank] + share), ".0f"),
            )
            for rank in law.measured_ranks
            if rank in law.rank_weights
        ),
    )
    prefix = (
        _rank_native(per_kill, ".0f"),
        _rank_native(word),
        _rank_native(unit[0], "g"),
        _rank_native(unit[1]),
        _rank_native(weight[0], "g"),
    )
    crime = (_rank_native(share, "g"),) if share else ()
    args = (*prefix, *crime, _rank_native(ranks), _rank_native(per_hour, "g"), _rank_native(sessions))
    if share:
        cases = (
            Ctx(
                "ranking.ranked-kill.crime.count.pppp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.sppp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.pspp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.sspp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.ppsp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.spsp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.pssp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.sssp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.ppps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.spps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.psps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.ssps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.ppss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.spss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.psss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.crime.count.ssss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4} + crime {5}) ; par rang : {6} ; {7} kills à "
                    "l'heure (médiane de tes {8} session(s))"
                ),
                *args,
            ),
        )
        counts = (prose.count_ref(0), prose.count_ref(3), prose.count_ref(7), prose.count_ref(8))
    else:
        cases = (
            Ctx(
                "ranking.ranked-kill.plain.count.pppp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.sppp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.pspp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.sspp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.ppsp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.spsp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.pssp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.sssp",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.ppps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.spps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.psps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.ssps",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.ppss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.spss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.psss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
            Ctx(
                "ranking.ranked-kill.plain.count.ssss",
                (
                    "{0} mérites par kill {1} : unité {2} (médiane de {3} kill(s)) × (rang "
                    "moyen de tes cibles {4}) ; par rang : {5} ; {6} kills à l'heure "
                    "(médiane de tes {7} session(s))"
                ),
                *args,
            ),
        )
        counts = (prose.count_ref(0), prose.count_ref(3), prose.count_ref(6), prose.count_ref(7))
    detail = prose.legacy_decimal_replace(prose.counted_text(cases, counts))
    if not local:
        if prose.is_structured():
            detail = prose.add(
                detail,
                prose.text(N_(" ; unité mesurée ailleurs : d'un système à l'autre, elle va du simple au double")),
            )
        else:
            detail += prose.text(N_(" ; unité mesurée ailleurs : d'un système à l'autre, elle va du simple au double"))
    if historical:
        note = prose.text(N_(" · estimation issue des mesures antérieures à la version 4.5"))
        detail = prose.add(detail, note) if prose.is_structured() else detail + note
        confidence = "C"
    elif local and unit[1] >= rules.score.min_samples:
        confidence = "A"
    else:
        confidence = "B" if unit[1] >= rules.score.min_samples and sessions > 1 else "C"
    return ActivityScore(
        "power_kills", _activity_name(activity), round(per_kill * per_hour, 1), confidence, detail, source="measured"
    )


@dataclass(frozen=True, slots=True)
class SquadronEffect:
    """Ce que les avantages de ton escadron ajoutent dans CE système.

    L'avantage principal vaut partout ; celui de faction seulement dans les systèmes tenus par la faction de
    l'escadron (mise à jour Vanguards). Les deux sont ceux de la période qui vaut (l'historique des avantages, 2 octobre
    2026). Les mesures en sont débarrassées là et quand ils valaient — les fragments de chaque session de minage
    (`score.calibrate`, `site_fragments`), les mérites de chaque vente et de chaque don (`score.fit_law`) — : ils
    s'ajoutent donc toujours ici, là où ils valent.
    """

    fragments: float = 0.0
    merits: float = 0.0
    notes: tuple[str, ...] = ()  # tout ce qui a été décidé ici : la preuve
    fragment_notes: tuple[str, ...] = ()  # seulement ceux qui relèvent le débit
    merit_notes: tuple[str, ...] = ()  # seulement ceux qui relèvent le paiement

    @property
    def label(self) -> str:
        """Ce qui explique le débit, à écrire dans le facteur des tonnes par heure."""
        return _joined(prose.text(N_(" ; ")), self.fragment_notes)

    @property
    def merit_label(self) -> str:
        """Ce qui explique le paiement, à écrire dans le facteur des mérites par tonne."""
        return _joined(prose.text(N_(" ; ")), self.merit_notes)


_SAME_PLACE: Any = object()  # les fragments se jugent dans le système évalué, sauf minerai extrait ailleurs


def squadron_effects(
    state: Mapping[str, str] | None,
    rules: GameRules,
    *,
    system_faction: str | None,
    mining_faction: Any = _SAME_PLACE,
    moment: str | datetime | None = None,
) -> SquadronEffect:
    """Resolve the squadron advantages effective at the given time, using the current configured period when no
    time is supplied. Apply the merit advantage in the system paying the reward and the fragment advantage in
    the extraction system. Calibrated measurements have already had the historical advantage removed.
    """
    period = current_squadron(state) if moment is None else squadron_at(state, moment)
    if period is None:
        return SquadronEffect()
    faction = period.faction or str((state or {}).get("faction") or "")
    # « MA Corp » saisi vaut « M.A. Corp. » du jeu : sans cela, l'avantage de faction ne jouait nulle part
    here = same_faction(faction, system_faction)
    mined = here if mining_faction is _SAME_PLACE else same_faction(faction, mining_faction)
    fragments = merits = 0.0
    notes: list[str] = []
    applied: dict[str, list[str]] = {"fragments": [], "merits": []}
    for slot, key in (("principal", period.principal), ("faction", period.faction_advantage)):
        advantage = rules.squadron.get(str(key or ""))
        if advantage is None:
            continue
        where = (
            prose.text(N_("avantage principal"))
            if slot == "principal"
            else prose.text(N_("avantage de faction ({0})"), _rank_native(faction, ""))
        )
        if not advantage.effect or not advantage.value:
            # An active benefit with no modeled effect is shown on the sheet and contributes nothing to the score.
            if slot == "principal" or here:
                notes.append(
                    prose.text(
                        N_("{0} : {1}, non compté (aucun effet modélisé)"),
                        _rank_native(where, ""),
                        _rank_native(_advantage_name(advantage.key), ""),
                    )
                )
            continue
        if slot == "faction" and not (mined if advantage.effect == "fragments" else here):
            continue
        if advantage.effect == "fragments":
            fragments += float(advantage.value)
        else:
            merits += float(advantage.value)
        note = prose.text(
            N_("{0} : {1} +{2}"),
            _rank_native(where, ""),
            _rank_native(_advantage_name(advantage.key), ""),
            _rank_native(float(advantage.value), ".0%"),
        )
        notes.append(note)
        applied.setdefault(advantage.effect, []).append(note)
    return SquadronEffect(
        fragments=fragments,
        merits=merits,
        notes=tuple(notes),
        fragment_notes=tuple(applied["fragments"]),
        merit_notes=tuple(applied["merits"]),
    )


def site_fragments(
    conn: sqlite3.Connection,
    address: int,
    squadron: Mapping[str, str] | None,
    rules: GameRules,
    *,
    session_ids: frozenset[int] | None = None,
) -> float:
    """Return the fraction of the locally measured extraction rate attributable to squadron fragment advantages.
    Weight each mining session with the advantage active for its period and faction. An absent squadron or
    missing sessions contribute zero.
    """
    if not squadron or (session_ids is not None and not session_ids):
        return 0.0
    tons = neutral = 0.0
    cache: dict[tuple[int, str], str | None] = {}
    for row in conn.execute(
        "SELECT session_id, tons, started_at FROM mining_sessions"
        " WHERE system_address = ? AND tons > 0 AND vehicle IS NULL",
        (address,),
    ):  # le Rhino n'extrait pas de fragments d'astéroïde : ses sorties ne portent pas cet avantage
        if session_ids is not None and row["session_id"] not in session_ids:
            continue
        share = scoring.session_fragments(conn, rules, squadron, address, str(row["started_at"] or ""), cache)
        tons += float(row["tons"])
        neutral += float(row["tons"]) / (1.0 + share)
    if tons <= 0 or neutral <= 0:
        return 0.0
    return round(tons / neutral - 1.0, 4)


def _extraction_fragments(conn, address, method, summary, previous, memo, squadron, rules):
    if method != "laser" or summary.session_ids is None:
        return previous
    if not squadron or not summary.session_ids:
        return 0.0
    key = ("laser_fragments", address, frozenset(summary.session_ids))
    if key not in memo:
        memo[key] = site_fragments(conn, address, squadron, rules, session_ids=key[2])
    return memo[key]


def price_means(conn: sqlite3.Connection, rules: GameRules) -> dict[str, int]:
    """Prix moyens galactiques : ceux des marchés relevés (journal, EDDN, Ardent), à défaut ceux de la table
    mesurée des prix par état."""
    return {**rules.state_prices.means, **repo.commodity_means(conn)}


def confirmed_at(row: Mapping[str, Any]) -> str | None:
    """Date à laquelle le prix a été vu pour la dernière fois, inchangé : c'est elle qui date notre
    connaissance, pas la première apparition du prix."""
    keys = row.keys() if hasattr(row, "keys") else ()
    confirmed = row["last_confirmed_at"] if "last_confirmed_at" in keys else None
    observed = row["observed_at"] if "observed_at" in keys else None
    if confirmed and observed:
        return max(str(confirmed), str(observed))
    return str(confirmed or observed) if (confirmed or observed) else None


def price_decay(
    row: Mapping[str, Any], rules: GameRules, means: Mapping[str, int], now: datetime
) -> dict[str, Any] | None:
    """Ce qu'un prix relevé vaut aujourd'hui, d'après son âge et son niveau (table mesurée).

    Un prix dopé tient trois jours puis s'use : au bout d'une semaine, la moitié de ces prix ont perdu
    37 % ou plus. Un prix ordinaire ne bouge pas. None quand il n'y a rien à retirer.
    """
    price = row.get("sell_price")
    commodity = str(row.get("commodity") or "")
    age = age_hours(now, confirmed_at(row))
    if not price or age is None:
        return None
    if (validity := ranking_refresh.observing.get()) is not None:
        validity.means.add(commodity)
    mean = means.get(commodity) or rules.state_prices.means.get(commodity)
    found = rules.price_decay.factor(float(price), mean, age)
    if found is None:
        return None
    share, step = found
    if share >= 1.0:
        return None
    return {
        "seen_price": int(price),
        "price": int(round(float(price) * share)),
        "share": share,
        "age_hours": round(age, 1),
        "step_hours": step,
        "level": rules.price_decay.level(float(price), float(mean or 0)),
    }


def _price_decay_ui(info: Mapping[str, Any], ui: Lang) -> str:
    """Keep the existing day/hour boundary and numeric formats, with an explicit shell."""
    days = float(info.get("age_hours") or 0) / 24.0
    when = (
        ui.tr(N_("{0} j")).format(f"{days:.0f}")
        if days >= 1
        else ui.tr(N_("{0} h")).format(f"{float(info.get('age_hours') or 0):.0f}")
    )
    return ui.tr(
        N_(
            "prix de {0} cr/t confirmé pour la dernière fois il y a {1} : un prix "
            "dopé n'en garde que {2} à cet âge (mesuré), soit ~{3} cr/t attendus"
        )
    ).format(
        ui.quantity(int(info["seen_price"])),
        when,
        ui.tr("{0} %").format(ui.decimal(float(info["share"]) * 100, 0)),
        ui.quantity(int(info["price"])),
    )


def price_decay_text(info: Mapping[str, Any], *, ui_lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Show the measured price trend alongside the range and date of the underlying quote."""
    if ui_lang is not None:
        return _price_decay_ui(info, ui_lang)
    days = float(info.get("age_hours") or 0) / 24.0
    when = (
        prose.text(N_("{0} j"), _rank_native(days, ".0f"))
        if days >= 1
        else prose.text(N_("{0} h"), _rank_native(float(info.get("age_hours") or 0), ".0f"))
    )
    result = prose.text(
        N_(
            "prix de {0} cr/t confirmé pour la dernière fois il y a {1} : un prix "
            "dopé n'en garde que {2} à cet âge (mesuré), soit ~{3} cr/t attendus"
        ),
        _rank_native(int(info["seen_price"]), ","),
        _rank_native(when, ""),
        _rank_native(float(info["share"]), ".0%"),
        _rank_native(int(info["price"]), ","),
    )
    return prose.legacy_decimal_replace(result, ",", "\u202f")


def expected_price_text(info: Mapping[str, Any], *, ui_lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Pourquoi un prix retenu diffère du dernier relevé : l'état BGS d'aujourd'hui, ou l'âge du relevé."""
    if ui_lang is not None:
        return (
            state_price_text(info, ui_lang=ui_lang, terms_code=terms_code)
            if info.get("state")
            else price_decay_text(info, ui_lang=ui_lang, terms_code=terms_code)
        )
    return state_price_text(info) if info.get("state") else price_decay_text(info)


def _buys(row: Mapping[str, Any], minimum: int) -> bool:
    """Whether an observed demand bracket qualifies this price as a comparable order."""
    bracket = row.get("demand_bracket")
    if bracket is not None:
        return int(bracket) >= minimum
    return False


def apply_sibling_prices(
    rows: list[dict[str, Any]],
    current: Mapping[int, Mapping[str, Any] | None],
    names: Mapping[int, Any],
    rules: GameRules,
    now: datetime | None,
    sources: Iterable[Mapping[str, Any]] | None = None,
    max_age_hours: float | None = None,
    *,
    means: Mapping[str, int] | None = None,
) -> None:
    """Le prix d'une station relevé il y a plus d'un jour, quand une station sœur l'a relevé depuis : même système, même
    faction qui la tient, dans le même état, relevé fait sous cet état et plus récent d'au moins un jour
    (`[market] state_price_min_age_hours`), les deux achetant la marchandise (palier de demande au moins
    `sibling_min_bracket`). Le prix de la sœur remplace le sien, et la ligne garde ce qu'elle disait (`sibling_price`).

    Sur 2 359 paires de stations sœurs qui achètent à forte demande, les prix,
    relevés à moins de 24 h l'un de l'autre sous le même état, sont identiques dans 82 % des cas et à 5 % près dans
    90 %. Au palier zéro, seules 44 % des paires sont à 5 % près. `current` : l'état d'aujourd'hui de chaque station
    (`station_now`), avec le début de cet état quand l'historique de la faction le date (`since`, `state_starts`),
    sinon le relevé de l'état fait foi. Les sources peuvent provenir de toute station fixe ouverte et autorisée
    du système, quel que soit le pad. Une sœur plus ancienne que `max_age_hours` ne corrobore aucun prix.
    """
    if now is None:
        return
    market = rules.state_prices
    minimum, gap = market.sibling_min_bracket, market.min_age_hours

    def key(row: Mapping[str, Any]) -> tuple[int | None, str, tuple[str, ...], str] | None:
        state = current.get(int(row["market_id"]))
        if (
            not state
            or state.get("state_conflict")
            or not state.get("faction")
            or not state.get("at")
            or not state.get("complete")
        ):
            return None
        return (
            state.get("system_address") or row.get("system_address"),
            str(state["faction"]).strip().lower(),
            tuple(sorted(state.get("states") or [])),
            str(row["commodity"]),
        )

    fresh: dict[tuple[int | None, str, tuple[str, ...], str], list[Mapping[str, Any]]] = {}
    for original in rows if sources is None else sources:
        if any(original.get(k) for k in ("sibling_price", "state_price", "price_decay")):
            continue
        row = dict(original)  # Inputs and outputs can share dictionaries; a projection never becomes a donor.
        found = key(row)
        seen = confirmed_at(row)
        age = age_hours(now, seen)
        if (
            found is None
            or age is None
            or age < 0
            or max_age_hours is not None
            and age > max_age_hours
            or (row.get("sell_price") or 0) <= 0
            or not _buys(row, minimum)
        ):
            continue
        state = current.get(int(row["market_id"])) or {}
        if str(seen) < str(state.get("since") or state.get("at") or ""):
            continue  # relevé d'avant l'état d'aujourd'hui : il ne dit pas le prix de cet état
        fresh.setdefault(found, []).append(row)
    if not fresh:
        return
    for row in rows:
        found = key(row)
        seen = confirmed_at(row)
        age = age_hours(now, seen)
        if (
            found is None
            or age is None
            or age < gap
            or (row.get("sell_price") or 0) <= 0
            or not _buys(row, minimum)
            or any(row.get(k) for k in ("sibling_price", "state_price", "price_decay"))
        ):
            continue
        state = current[int(row["market_id"])]
        regime_start = state.get("since") or state["at"]
        siblings = [
            other
            for other in fresh.get(found, ())
            if int(other["market_id"]) != int(row["market_id"])
            and str(confirmed_at(other)) >= regime_start
            and (other_age := age_hours(now, confirmed_at(other))) is not None
            and other_age <= age - gap
        ]
        if not siblings:
            continue
        sibling = max(
            siblings,
            key=lambda o: (str(confirmed_at(o) or ""), int(o.get("demand_bracket") or 0), -int(o["market_id"])),
        )
        price = int(sibling["sell_price"])
        row["sibling_price"] = {
            "seen_price": int(row["sell_price"]),
            "price": price,
            "station": names.get(int(sibling["market_id"])),
            "market_id": int(sibling["market_id"]),
            "source": sibling.get("source"),
            "direct_at": confirmed_at(row),
            "seen_at": confirmed_at(sibling),
            "bracket": sibling.get("demand_bracket"),
            "faction": state.get("faction"),
            "states": list(state.get("states") or []),
        }
        row["sell_price"] = price


def state_starts(
    conn: sqlite3.Connection,
    current: Mapping[int, dict[str, Any] | None],
    stations: Mapping[int, Any],
    system_address: int | None = None,
) -> dict[int, faction_states.SystemReadings]:
    """Date le début de l'état d'aujourd'hui de chaque station (`since`), d'après l'historique de la faction qui la
    tient dans son système (`repo.state_since`) : un relevé fait sous cet état, avant ton dernier saut, en dit le prix.
    `system_address` : le système des stations quand leur fiche ne le porte pas (celles d'une évaluation). Lu une fois
    par faction et par système."""
    memo, systems = {}, {}
    for market_id, state in current.items():
        station = stations.get(market_id)
        if not state or station is None or not state.get("faction"):
            continue
        keys = station.keys() if hasattr(station, "keys") else ()
        address = station["system_address"] if "system_address" in keys else None
        address = address if address is not None else system_address
        if address is None:
            continue
        if address not in systems:
            extra = (
                faction_states.retained(conn, address)
                if repo._table_exists(conn, "current_faction_state_evidence")
                else {}
            )
            systems[address] = faction_states.SystemReadings(
                conn, address, repo.local_faction_state_witness(conn, address), extra
            )
        system = systems[address]
        observations = set()
        qualify = partial(system.qualify, market_id, points=observations)
        if state.get("source") in ("saut", "amarrage"):
            if "controlling_faction" in keys:
                qualified = station_now(station, qualify=qualify)
                if qualified is not None:
                    state.clear()
                    state.update(qualified)
            else:
                qualify(state)
        state.pop("legacy_state", None)
        state.pop("since", None)
        state.pop("earlier_reading", None)
        state.pop("active_since", None)
        state.pop("previous", None)
        if state.get("state_conflict"):
            continue
        if not state.get("states") and not state.get("complete"):
            state["state"] = None
            continue
        states = tuple(sorted(state.get("states") or []))
        partial_state = not state.get("complete")
        points = frozenset(observations)
        groups = [states]
        if partial_state and len(states) > 1:
            groups.extend((active,) for active in states)
        for group in groups:
            key = (int(address), str(state["faction"]), group, partial_state, points)
            if key not in memo:
                memo[key] = faction_states.periods(
                    conn, address, state["faction"], group, system.witness, observations=points, partial=partial_state
                )
            since, previous = memo[key]
            if group != states:
                if since:
                    state.setdefault("active_since", {})[group[0]] = since
                continue
            if since:
                state["since"] = since
            if previous:
                state["previous"] = previous
    return systems


def _observe_rounded_age(validity: ranking_refresh.Validity, hours: float, unit_hours: int) -> None:
    """The displayed whole hour or day changes at the next half-unit. Recompute at ties."""
    next_hours = (math.ceil(hours / unit_hours - 0.5) + 0.5) * unit_hours
    validity.limit((next_hours - hours) * 3600)


def sibling_price_text(info: Mapping[str, Any], now: datetime | None = None) -> str:
    """Describe the local observation and a newer comparable station price, identifying the source station, its age
    and the resulting estimate.
    """
    when = ""
    if now is not None and info.get("seen_at"):
        age = age_hours(now, str(info["seen_at"]))
        if age is not None:
            if (validity := ranking_refresh.observing.get()) is not None:
                validity.limit((48 - age) * 3600)
                _observe_rounded_age(validity, age, 24 if age >= 48 else 1)
            when = (
                prose.text(N_(", relevé il y a {0} j"), _rank_native(age / 24, ".0f"))
                if age >= 48
                else prose.text(N_(", relevé il y a {0} h"), _rank_native(age, ".0f"))
            )
    who = info.get("station") or prose.text(N_("une station sœur"))

    def credits(value: Any) -> str:
        return f"{int(value):,}".replace(",", "\u202f")

    if info.get("price_decay") and info.get("direct_price") is not None:
        return prose.text(
            N_(
                "Le prix relevé ici était de {0} cr/t. Le {1}, {2} cotait {3} cr/t. "
                "L’âge de ce relevé ramène l’estimation à {4} cr/t."
            ),
            _rank_native(credits(info["seen_price"]), ""),
            _rank_native(fmt_day(info["seen_at"]), ""),
            _rank_native(who, ""),
            _rank_native(credits(info["direct_price"]), ""),
            _rank_native(credits(info["price"]), ""),
        )
    return prose.text(
        N_(
            "prix de {0} cr/t relevé plus tôt ; {1}, tenue par la même faction "
            "dans le même état, achète d'ordinaire au même prix : ≈ {2} cr/t{3}"
        ),
        _rank_native(credits(info["seen_price"]), ""),
        _rank_native(who, ""),
        _rank_native(credits(info["price"]), ""),
        _rank_native(when, ""),
    )


def _unchanged_bid_stamps(conn: sqlite3.Connection, row: Mapping[str, Any]) -> list[str]:
    """Dates of this station bid since its last contrary observation, including late arrivals."""
    seen = confirmed_at(row)
    market = (row["market_id"], row["commodity"])
    latest = conn.execute(
        "SELECT sell_price,demand,demand_bracket,observed_at,last_confirmed_at FROM market_observations"
        " WHERE market_id=? AND commodity=? AND is_latest=1",
        market,
    ).fetchone()
    if (
        not latest
        or latest[0] != row["sell_price"]
        or seen != max(latest[3], latest[4])
        or row.get("observed_at") not in latest[3:]
    ):
        return []
    bid = tuple(latest[:3])
    dates = set()
    interrupted = ""
    # The commodity/date index would visit the same mineral throughout the galaxy.
    for first, last, price, demand, bracket, kind in conn.execute(
        "SELECT observed_at,last_confirmed_at,sell_price,demand,demand_bracket,change_kind"
        " FROM market_observations INDEXED BY ix_market_observations_latest"
        " WHERE market_id=? AND commodity=? AND observed_at<=?",
        (*market, seen),
    ):
        covered = (first, last) if last and last <= seen else (first,)
        if (price, demand, bracket) == bid and kind != "prohibited":
            dates.update(covered)
        else:
            interrupted = max(interrupted, *covered)
    return sorted((stamp for stamp in dates if stamp > interrupted), reverse=True)


def _apply_state_prices(
    rows: list[dict[str, Any]],
    stations: Mapping[int, Any],
    rules: GameRules,
    means: Mapping[str, int],
    now: datetime | None = None,
    max_age_hours: float | None = None,
    conn: sqlite3.Connection | None = None,
) -> None:
    """Keep direct bids unless a comparable newer market or a dated owner state supports a different price."""
    for row in rows:
        row.setdefault("direct_price", row.get("sell_price"))
    current = {market_id: station_now(station) for market_id, station in stations.items()}
    names = {market_id: station["station_name"] for market_id, station in stations.items()}
    systems = state_starts(conn, current, stations) if conn is not None else {}
    as_of = iso_utc(now) if now else None
    validity = ranking_refresh.observing.get()

    def witness_expires(stamp: str) -> None:
        # The SQL and journal comparisons use UTC strings at whole seconds.
        # For a legacy timestamp with a different spelling, replay the comparison.
        try:
            moment = parse_timestamp(stamp)
            canonical = iso_utc(moment) == stamp
        except ValueError:
            canonical = False
        validity.limit((moment - now).total_seconds() if canonical else 0)

    @cache
    def witnessed(market_id: int, states: frozenset[str], at: str, until: str) -> bool:
        state = current[market_id]
        if not state or not state.get("complete") or not at or at > until:
            return False
        system = systems.get(state.get("system_address"))
        if system is None:
            return False
        return system.quoted_under(
            market_id,
            state["faction"],
            states,
            at,
            until,
            as_of or until,
            on_expiry=witness_expires if validity is not None and now is not None else None,
        )

    apply_sibling_prices(rows, current, names, rules, now, max_age_hours=max_age_hours)
    for row in rows:
        now_state = current.get(int(row["market_id"]))
        row["station_now"] = now_state
        if any(row.get(k) for k in ("sibling_price", "state_price", "price_decay")):
            continue  # le prix d'une sœur relevé sous l'état d'aujourd'hui : rien d'autre à corriger
        info = state_price(row, now_state, rules, means, now, witnessed=witnessed)
        if info is not None:
            if (info["price"] < row["sell_price"] or "previous_states" in info) and systems and now_state["complete"]:
                market_id = int(row["market_id"])
                if any(
                    witnessed(market_id, frozenset(now_state["states"]), stamp, now_state["at"])
                    for stamp in _unchanged_bid_stamps(conn, row)
                ):
                    continue
            row["state_price"] = info
            row["sell_price"] = info["price"]


def _carrier_spacing(
    position: tuple[float, float, float] | None,
    power: str | None,
    carriers: Mapping[str, list[tuple[float, float, float]]] | None,
    rules: GameRules,
) -> float | None:
    """Distance au carrier forteresse connu le plus proche de la même puissance, s'il est sous l'espacement.

    Un carrier n'est normalement pas placé à moins de `carrier_min_spacing_ly` d'un autre de la même puissance
    (deux exceptions sur 389 carriers connus). Un
    Stronghold qui a déjà un carrier voisin n'en porte donc probablement pas : ce n'est pas une preuve, la
    vérification sur place reste dans la liste, mais elle dit lesquels valent le détour.
    """
    known = (carriers or {}).get(str(power or ""))
    if position is None or not known or not rules.carrier_min_spacing_ly:
        return None
    nearest = min(math.dist(position, other) for other in known)
    return nearest if nearest <= rules.carrier_min_spacing_ly else None


def _carrier_moot(candidate: Candidate, rules: GameRules) -> bool:
    """La vérification d'absence du carrier forteresse est-elle sans objet ici ? Les règles qui la disent « sans objet »
    en fin d'évaluation : un carrier ne tient que dans un Stronghold (`only_in_stronghold`), l'état Powerplay manque, ou
    ton effet ici est le renforcement ou l'acquisition (ton carrier ne gêne que la déstabilisation de tes ennemis)."""
    return (
        (rules.carrier_only_in_stronghold and candidate.powerplay_state not in (None, "Stronghold"))
        or candidate.powerplay_state is None
        or candidate.pp_activity in ("reinforcement", "acquisition")
    )


def _carrier_status(conn: sqlite3.Connection, address: int, stations: list[sqlite3.Row]) -> tuple[str, dict[str, Any]]:
    for station in stations:
        if station["is_stronghold_carrier"]:
            return "présent", {"station": station["station_name"], "seen_at": station["last_seen_at"]}
    row = conn.execute(
        # Restrict by system first: the class index otherwise scans every
        # carrier sighting for each candidate. Preserve its timestamp/rowid
        # order when several signals in this system match.
        "SELECT last_seen_at, last_source FROM ("
        " SELECT rowid, last_seen_at, last_source, signal_class FROM signal_sightings"
        " WHERE system_address = ? LIMIT -1"
        ") WHERE signal_class = 'stronghold_carrier' ORDER BY last_seen_at, rowid LIMIT 1",
        (address,),
    ).fetchone()
    if row is not None:
        return "présent", {"signal_seen_at": row[0], "source": row[1]}
    return "inconnu", {}


def _site_evidence(
    commodity: str,
    site: dict[str, Any] | None,
    prospecting: dict[str, dict[str, Any]],
    hotspots_by_ring: dict[str, Any],
    method: str = "laser",
) -> tuple[dict[str, Any] | None, bool]:
    """Ce que l'anneau du site dit de la marchandise : tes prospections et la présence d'un hotspot."""
    if site is None or not site.get("key"):
        return None, False
    key = site["key"]
    record, _body = _ring_record(key, hotspots_by_ring)
    hotspot = commodity in ((record or {}).get("signals") or {})
    # A retained event is not proof of a different physical asteroid. The
    # existing verification thresholds and yield model require that proof;
    # event-level observations remain separately available for description.
    return None, hotspot


def _rounded_product(a: float, b: float, digits: int) -> float | None:
    """Keep a real zero, but do not turn a positive product into a false zero."""
    result = a * b
    if not math.isfinite(result):
        return None
    rounded = round(result, digits)
    return None if a > 0 and b > 0 and rounded == 0 else rounded


def _value_index(price: int | None, prospect: dict[str, Any] | None) -> float | None:
    """Prix × part mesurée de la marchandise dans les astéroïdes du site : valeur par astéroïde, mesurée."""
    if prospect is None or not prospect["hits"] or not price:
        return None
    return _rounded_product(float(price), float(prospect["share"]), 1)


def _demand_floor(minimum: int, capacity: int | None) -> int:
    return minimum if capacity is None else min(minimum, max(capacity // 2, 1))


def _market_quote(row, station, now: datetime, max_age_hours: float) -> dict[str, Any]:
    """Market evidence shared by all extraction sites and ships using this observation."""
    confirmed = confirmed_at(row)
    age = age_hours(now, confirmed)
    price = row["sell_price"]
    now_state = row.get("station_now")
    return {
        "commodity": row["commodity"],
        "sell_price": price,
        "direct_price": row.get("direct_price", price),
        "old_quote": age is None or not 0 <= age <= max_age_hours,
        "demand": row["demand"],
        "demand_consumed": row.get("demand_consumed"),
        "state_price": row.get("state_price"),
        "price_decay": row.get("price_decay"),
        "sibling_price": row.get("sibling_price"),
        "demand_bracket": row.get("demand_bracket"),
        "observed_at": row["observed_at"],
        "confirmed_at": confirmed,
        "age_hours": None if age is None else round(age, 1),
        "source": row["source"],
        "station": station["station_name"],
        "market_id": (
            row["market_id"]
            if "market_id" in row.keys()
            and "market_id" in station.keys()
            and type(row["market_id"]) is int
            and row["market_id"] > 0
            and row["market_id"] == station["market_id"]
            else None
        ),
        "pad": station["max_pad"],
        "dist_ls": station["dist_from_star_ls"],
        "station_state": now_state["state"] if now_state else bgs_state(station["faction_state"]),
        "station_states": list(now_state["states"]) if now_state else None,
        "station_state_at": now_state["at"] if now_state else None,
        **({"state_conflict_at": now_state["at"]} if now_state and now_state.get("state_conflict") else {}),
        "station_faction": now_state.get("faction") if now_state else None,
        "station_economy": station["economy"],
        "station_status": station["status"],
    }


def _option_row(
    quote: dict[str, Any],
    settings: Settings,
    goals: Goals,
    system_name: str,
    *,
    method: str | None,
    compatible: bool | None,
    site: str | None,
    prospect: dict[str, Any] | None,
    hotspot: bool,
    prior: float | None,
    capacity: int | None = None,
    demand_limits_sale: bool = False,
) -> dict[str, Any]:
    """Value this quote for an extraction method, site and useful hold."""
    price = quote["sell_price"]
    demand = int(quote["demand"] or 0)
    if demand_limits_sale:
        floor = _demand_floor(settings.min_demand, capacity)
        share = None if capacity is None or capacity <= 0 else min(1.0, demand / capacity)
    else:
        floor = 0
        share = None if capacity is None or capacity <= 0 else 1.0
    weight = 1.0 if share is None else share
    index = _value_index(price, prospect)
    market_usable = (price or 0) > 0 and demand >= floor
    if hotspot and method == "core" and price:
        prior_index: float | None = float(price)
    elif prior is not None and price:
        prior_index = _rounded_product(float(price), prior, 1)
    else:
        prior_index = None
    return {
        **quote,
        "station_states": list(quote["station_states"]) if quote["station_states"] is not None else None,
        "demand_share": share,
        "ring_compatible": compatible,
        "site": site,
        "method": method,
        "prospect": prospect,
        "hotspot": hotspot,
        "prior": prior,
        "index": None if index is None else _rounded_product(index, weight, 1),
        "prior_index": None if prior_index is None else _rounded_product(prior_index, weight, 1),
        "community_goal": goals.get((system_name.lower(), (quote["station"] or "").lower())),
        "market_usable": market_usable,
        "usable": market_usable,
    }


OWN_SALES_HOURS = 48.0  # tes ventes plus récentes que le relevé d'une demande lui sont retranchées


def _consumed_demand(confirmed, sales, now, refill_minutes):
    consumed = 0
    for sold_at, tons in sales:
        if confirmed and sold_at <= confirmed:
            continue
        share = 1.0
        if now is not None:
            elapsed = age_hours(now, sold_at)
            if elapsed is None:
                ranking_refresh.uncertain_clock()
            if elapsed is not None and elapsed < 0:
                # The sale starts consuming demand at its own timestamp.
                if (validity := ranking_refresh.observing.get()) is not None:
                    validity.limit(-elapsed * 3600)
                continue
            if elapsed is not None and refill_minutes > 0:
                share = max(0.0, 1.0 - elapsed * 60.0 / refill_minutes)
                if share > 0:
                    ranking_refresh.uncertain_clock()
            elif elapsed is not None and (validity := ranking_refresh.observing.get()) is not None:
                # Without a refill the sale counts until the source query's lookback ends.
                validity.limit(max(0.0, (OWN_SALES_HOURS - elapsed) * 3600))
        consumed += int(round(tons * share))
    return consumed


def _adjust_demand(
    rows: list[sqlite3.Row],
    sold: Mapping[tuple[int, str], list[tuple[str, int]]],
    now: datetime | None = None,
    refill_minutes: float = 25.0,
) -> list[dict[str, Any]]:
    """Estimate remaining demand from the quoted amount and subsequent sales. A sale's contribution declines across
    the configured refill interval.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        key = (int(data["market_id"]), str(data["commodity"]))
        sales = sold.get(key)
        consumed = _consumed_demand(confirmed_at(data), sales, now, refill_minutes) if sales else 0
        if consumed and data.get("demand"):
            data["demand"] = max(0, int(data["demand"]) - consumed)
            data["demand_consumed"] = consumed
        out.append(data)
    return out


def _basket_refined(summary: trials.TrialSummary) -> dict[str, int]:
    """La composition du panier : tes dernières sessions d'abord (ta façon de raffiner d'aujourd'hui, pas celle de tes
    débuts), sinon toutes."""
    source = summary.recent_refined or summary.refined
    return {str(k): int(v) for k, v in (source or {}).items() if int(v) > 0}


def _basket_price_receipt(value: Any, keys: tuple[str, ...]) -> dict[str, Any] | None:
    """Keep only received price-provenance fields, including independent dates."""
    if not isinstance(value, Mapping):
        return None
    return {key: list(value[key]) if type(value[key]) is list else value[key] for key in keys if key in value}


def _basket_option_receipt(option: Mapping[str, Any]) -> dict[str, Any]:
    """Copy only source-owned fields; a missing market identity stays missing."""
    result = {
        key: option.get(key)
        for key in (
            "commodity",
            "market_id",
            "station",
            "sell_price",
            "observed_at",
            "confirmed_at",
            "source",
            "merits_per_ton",
            "usable",
            "method",
            "site",
            "rearm",
        )
    }
    sibling = option.get("sibling_price")
    result["sibling_price"] = _basket_price_receipt(
        sibling,
        (
            "seen_price",
            "direct_price",
            "price",
            "station",
            "market_id",
            "source",
            "direct_at",
            "seen_at",
            "bracket",
            "faction",
            "states",
        ),
    )
    decay_keys = ("seen_price", "price", "share", "age_hours", "step_hours", "level", "confirmed_at")
    if result["sibling_price"] is not None and isinstance(sibling.get("price_decay"), Mapping):
        result["sibling_price"]["price_decay"] = _basket_price_receipt(sibling["price_decay"], decay_keys)
    result["state_price"] = _basket_price_receipt(
        option.get("state_price"),
        (
            "seen_price",
            "price",
            "ratio",
            "state",
            "states",
            "faction",
            "state_at",
            "source",
            "mean",
            "previous",
            "previous_ratio",
            "previous_states",
            "combined",
        ),
    )
    result["price_decay"] = _basket_price_receipt(option.get("price_decay"), decay_keys)
    return result


_BASKET_RECEIPT_MAX_ROWS = 256
_BASKET_RECEIPT_MAX_BYTES = 32 * 1024


def _bounded_basket_receipt(value: dict[str, Any]) -> dict[str, Any]:
    """Refuse oversized or non-JSON proof without changing the computation."""
    rows = value.get("rows")
    if isinstance(rows, list) and len(rows) > _BASKET_RECEIPT_MAX_ROWS:
        return {"state": "unavailable", "reason": "receipt_limit"}
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, OverflowError, UnicodeError):
        return {"state": "unavailable", "reason": "receipt_invalid"}
    if size > _BASKET_RECEIPT_MAX_BYTES:
        return {"state": "unavailable", "reason": "receipt_limit"}
    return value


def _basket_plan(summary: trials.TrialSummary, options: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Le plan de vente du panier : chaque marchandise du panier à son meilleur acheteur utilisable (les mérites par
    tonne les plus hauts) ; celles qui ne se vendent pas ici n'y sont pas."""
    refined = _basket_refined(summary)
    plan: dict[str, dict[str, Any]] = {}
    for option in options:
        value = option.get("merits_per_ton")
        commodity = str(option.get("commodity") or "")
        if not option.get("usable") or value is None or commodity not in refined:
            continue
        retained = plan.get(commodity)
        if retained is None or (float(value), not option.get("old_quote"), not option.get("sibling_price")) > (
            float(retained.get("merits_per_ton") or 0.0),
            not retained.get("old_quote"),
            not retained.get("sibling_price"),
        ):
            plan[commodity] = option
    return plan


def _old_plan_price(plan: Mapping[str, Mapping[str, Any]]) -> bool:
    return any(option.get("old_quote") and (option.get("merits_per_ton") or 0) > 0 for option in plan.values())


def _plan_value(plan: Mapping[str, Mapping[str, Any]], refined: Mapping[str, int]) -> float:
    """Mérites par tonne d'un panier vendu selon `plan`, l'invendable compté pour zéro."""
    total = sum(refined.values())
    if not total:
        return 0.0
    return (
        sum(
            tons * float((plan.get(commodity) or {}).get("merits_per_ton") or 0.0)
            for commodity, tons in refined.items()
        )
        / total
    )


def _basket(
    summary: trials.TrialSummary,
    options: list[dict[str, Any]],
    where: str | None = None,
    *,
    receipt: list[dict[str, Any]] | None = None,
    selected: dict[str, Any] | None = None,
) -> Any:
    """Estimate merits per tonne from the locally mined cargo mix. Value each component at its best usable buyer
    and count unpriced components as zero. A support system can supply the mining measurements.
    """
    refined = _basket_refined(summary)
    total = sum(refined.values())
    if not total:
        return None
    plan = _basket_plan(summary, options)
    if selected is not None:
        commodity = str(selected.get("commodity") or "")
        if commodity in refined and any(option is selected for option in options) and selected.get("usable") is True:
            plan[commodity] = selected
    if receipt is not None:
        rows = []
        for commodity, tons in sorted(refined.items()):
            chosen = plan.get(commodity)
            rows.append(
                {
                    "commodity": commodity,
                    "tons": tons,
                    "valued": chosen is not None,
                    "option": None if chosen is None else _basket_option_receipt(chosen),
                }
            )
        receipt.append(
            _bounded_basket_receipt(
                {"rows": rows, "total_tons": total, "valued_tons": sum(r["tons"] for r in rows if r["valued"])}
            )
        )
    if not plan:
        return None  # A wholly unpriced composition cannot replace an available ratio or target price.
    best_value = {commodity: float(option.get("merits_per_ton") or 0.0) for commodity, option in plan.items()}
    value = _plan_value(plan, refined)
    parts = []
    for commodity, tons in sorted(refined.items(), key=lambda kv: -kv[1])[:4]:
        share = prose.text(
            N_("{0} {1}"),
            _rank_native(prose.term("commodity", commodity, short=True), ""),
            _rank_native(tons / total, ".0%"),
        )
        parts.append(
            share if commodity in best_value else prose.add(share, prose.text(N_(" (non valorisé dans ce calcul)")))
        )
    count = summary.recent_sessions if summary.recent_refined else summary.sessions
    which = (
        prose.plural_text(
            Nn_("tes {0} dernière(s) session(s)", "tes {0} dernière(s) session(s)"),
            prose.count_ref(0),
            _rank_native(count, ""),
        )
        if summary.recent_refined and count < summary.sessions
        else None
    )
    detail = prose.text(
        N_("panier de {0} {1} : {2}"),
        _rank_native(
            which
            or prose.plural_text(
                Nn_("tes {0} session(s)", "tes {0} session(s)"), prose.count_ref(0), _rank_native(summary.sessions, "")
            ),
            "",
        ),
        _rank_native(where or prose.text(N_("ici")), ""),
        _rank_native(_joined(", ", parts)),
    )
    return scoring.Factor(round(value, 2), "appui" if where else "site", detail, old_quote=_old_plan_price(plan))


def _option_rank(
    option: dict[str, Any],
    site_price: Mapping[str, float] | None = None,
    presence: float | None = None,
    unrated: frozenset[str] = frozenset(),
) -> tuple[bool, bool, float, bool, float, float, bool, bool, bool]:
    """Utilisables d'abord ; celles dont la méthode a un débit connu avant les autres (`unrated`,
    `score.unmeasured_methods` : le cœur sans session qui en ouvre un, D200) ; puis l'anneau (ou le corps) dont la
    meilleure option paie le plus ; dans l'anneau, mesurées par toi d'abord, puis valeur par astéroïde (mesurée, sinon a
    priori), puis prix.

    Une mesure ne parle que de son anneau : elle ne passe pas devant l'a priori d'un autre anneau du système. Ce que
    paie une option, pour le rang de son anneau comme pour départager deux options sans valeur par astéroïde (classe
    de l'anneau inconnue), est son prix ramené à sa présence quand elle est plus rare que `presence`, celle qui fonde
    le débit hors hotspot (`_presence_weight`, D195).
    """
    prospect = option.get("prospect")
    # mesurée : vue dans tes prospections, ou vue sur ce corps (raffinée par tes sorties du Rhino, notée à un
    # emplacement : `ground_seen`)
    measured = bool(prospect and prospect["hits"]) or ground_seen(option)
    index = option["index"] if prospect and prospect["hits"] else option.get("prior_index")
    if index is not None and presence and _a_priori(option) and float(option["prior"]) > float(presence):
        # An above-baseline presence outside a hotspot adds no extra throughput under the scoring rule.
        # Apply the same limit when ranking the targets.
        index = float(index) * float(presence) / float(option["prior"])
    group = (site_price or {}).get(str(option.get("site") or ""), 0)
    return (
        not option["usable"],
        # une méthode sans débit connu, sauf au sol là où tes sorties du Rhino ont raffiné cette marchandise
        option.get("method") in unrated and not option.get("ground_tons"),
        -group,
        not measured,
        -(index if index is not None else -1.0),
        -float(option["sell_price"] or 0) * _presence_weight(option, presence),
        bool(option.get("old_quote")),
        bool(option.get("sibling_price") or option.get("state_price") or option.get("price_decay")),
        bool(option.get("sibling_price")),
    )


def _apply_ring_measurements(
    options: list[dict[str, Any]],
    verification: VerificationRules,
    presence: float | None = None,
    mined: frozenset[str] = frozenset(),
    unrated: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Rank options without applying asteroid thresholds to unproven event counts."""
    # No producer currently proves the number of distinct asteroids required
    # by the verification thresholds. Do not discard a ring based on event
    # count or unqualified legacy measurements.
    weak: dict[str, str] = {}
    # Rank each ring by its best option, adjusting the plain-ring rate downward for lower target frequency.
    site_price: dict[str, float] = {}
    rated = [o for o in options if o["usable"] and (o.get("method") not in unrated or o.get("ground_tons"))]
    for option in rated or [o for o in options if o["usable"]]:
        site = str(option.get("site") or "")
        paid = float(option.get("sell_price") or 0) * _presence_weight(option, presence)
        site_price[site] = max(site_price.get(site, 0.0), paid)
    options.sort(key=lambda o: _option_rank(o, site_price, presence, unrated))
    return options, weak


def _sale_preview(options: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Fit each viable mineral before repeating one across tools and buyers in a bounded preview."""
    if len(options) <= limit or len({o.get("method") for o in options}) < 2:
        return options[:limit]
    seen = set()
    priorities = []
    for index, option in enumerate(options):
        group = bool(option["usable"]), option["commodity"]
        priorities.append((not group[0], group in seen, index))
        seen.add(group)
    indices = sorted(item[2] for item in sorted(priorities)[:limit])
    return [options[i] for i in indices]


def _ring_options(options: list[dict[str, Any]], weak: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Par anneau (ou corps posable) de site : ses trois meilleures options, pour l'arbitrage et la fiche."""
    out: dict[str, dict[str, Any]] = {}
    for option in options:
        site = option.get("site")
        if not site:
            continue
        entry = out.setdefault(
            site,
            {
                "site": site,
                "kind": "body" if option.get("method") == "planetary" else "ring",
                "usable": False,
                "weak": weak.get(site),
                "options": [],
            },
        )
        entry["usable"] = entry["usable"] or bool(option["usable"])
        if len(entry["options"]) < 3:
            prospect = option.get("prospect")
            measured = bool(prospect and prospect["hits"])
            entry["options"].append(
                {
                    "commodity": option["commodity"],
                    "sell_price": option.get("sell_price"),
                    "merits_per_ton": option.get("merits_per_ton"),
                    "demand": option.get("demand"),
                    "demand_share": option.get("demand_share"),
                    "station": option.get("station"),
                    "pad": option.get("pad"),
                    "method": option.get("method"),
                    "usable": bool(option["usable"]),
                    "hotspot": bool(option.get("hotspot")),
                    **(
                        {"laser_hotspot_status": option["laser_hotspot_status"]}
                        if option.get("laser_hotspot_status")
                        else {}
                    ),
                    "measured": measured,
                    "share": prospect["share"] if measured else None,
                    "prior": option.get("prior"),
                    "best_presence": option.get("best_presence"),
                    "measured_presence": option.get("measured_presence"),
                    "site": site,
                    "asteroids": prospect["asteroids"] if prospect else 0,
                    "reason": option.get("reason"),
                    "state_price": option.get("state_price"),
                    "price_decay": option.get("price_decay"),
                }
            )
    return out


def _unrated(calibration: scoring.Calibration, rules: GameRules, summary: trials.TrialSummary | None) -> frozenset[str]:
    """Les méthodes sans débit connu (`score.unmeasured_methods`), le sol rendu là où l'on mine quand tes sorties du
    Rhino y sont mesurées (`summary`, tes sessions de ce système ou de l'appui) : leur débit s'y lit."""
    unrated = scoring.unmeasured_methods(calibration, rules)
    if summary is not None and summary.vehicle_sessions:
        unrated = unrated - {"planetary"}
    return unrated


def _a_priori(option: Mapping[str, Any]) -> bool:
    """Une cible jugée sur l'a priori d'abondance seul : ni mesurée par toi, ni en hotspot, fréquence connue."""
    prospect = option.get("prospect")
    measured = bool(option.get("measured")) or bool(prospect and prospect.get("hits"))
    return not measured and not option.get("hotspot") and bool(option.get("prior"))


def _plain_presence_of(option: Mapping[str, Any]) -> float | None:
    """La présence hors hotspot d'une cible : la part des astéroïdes qui la portent. Vue dans tes prospections de
    l'anneau, celle qu'elles mesurent (`measured_presence`, D200 : une seule touche de diamants basse température au
    prospecteur rendait sinon le débit hors hotspot entier, 302 t/h) ; sinon l'a priori qui classe les options
    (`GameRules.frequency_of`), au mieux celle de la classe où ta méthode la prend le plus souvent (`best_presence`)
    quand rien ne la dit pour cet anneau. None en hotspot, au cœur (son débit ne suit pas la présence en surface,
    `score.FAMILY_OF_METHOD`), ou inconnue."""
    if option.get("hotspot") or option.get("method") in scoring.SEPARATE_ASTEROID_METHODS:
        return None
    prospect = option.get("prospect")
    measured = bool(option.get("measured")) or bool(prospect and prospect.get("hits"))
    if measured:
        found = option.get("measured_presence")
        return None if found is None else float(found)
    presence = option.get("prior")
    if presence is None:
        presence = option.get("best_presence")
    return None if presence is None else float(presence)


def _measured_presence(prospect: Mapping[str, Any] | None, prior: float | None, weight: int) -> float | None:
    """La présence qu'ont mesurée tes prospections d'un anneau : la part des astéroïdes qui portent la marchandise,
    ramenée vers l'a priori tant qu'ils sont peu nombreux ((touches + a priori × `weight`) ÷ (astéroïdes + `weight`),
    `weight` étant `prospect_min_asteroids`) ; sans a priori, la part seule dès `weight` astéroïdes ; None avant, sans
    touche, ou au cœur."""
    if not prospect or not prospect.get("hits") or prospect.get("method") != "laser":
        return None
    hits, asteroids = int(prospect["hits"]), int(prospect.get("asteroids") or 0)
    if prior is not None:
        measured = (hits + float(prior) * weight) / (asteroids + weight)
    elif asteroids >= weight:
        measured = hits / asteroids
    else:
        return None
    rounded = round(measured, 4)
    return None if measured > 0 and rounded == 0 else rounded


def _presence_weight(option: Mapping[str, Any], presence: float | None) -> float:
    """Part du débit hors hotspot de référence que garde une cible a priori : sa présence sur `presence`, celle qui
    fonde ce débit (`Calibration.plain_presence`), au plus 1 ; 1 pour toute autre cible (`score._plain_presence`)."""
    own = _plain_presence_of(option)
    if own is None or not presence:
        return 1.0
    return min(1.0, max(0.0, own) / float(presence))


def _hourly_at_demand(hourly: float | None, option: Mapping[str, Any]) -> float | None:
    """Apply the fraction of this ship's hold accepted at the chosen station."""
    share = option.get("demand_share")
    return round(hourly * float(share), 1) if hourly is not None and share is not None and share < 1.0 else hourly


def _placement_at_sale(
    placement: Mapping[str, Any] | None, option: Mapping[str, Any], *, route_known: bool = True
) -> dict[str, Any] | None:
    """Both ends use the same ship, sale, demand and trip as the ranking value."""
    if placement is None:
        return None
    return {
        **placement,
        "low_rate": _hourly_at_demand(placement["low_rate"], option) if route_known else None,
        "high_rate": _hourly_at_demand(placement["high_rate"], option) if route_known else None,
    }


def _ground_route(
    option: Mapping[str, Any],
    hourly: float | None,
    confidence: str | None,
    placement: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    route = {
        "site": option["site"],
        "commodity": option["commodity"],
        "station": option["station"],
        "merits_per_hour": hourly,
        "score_confidence": confidence,
    }
    if placement:
        route["ground_placement"] = placement
    if option.get("ground_rigs"):
        route["ground_rigs"] = option["ground_rigs"]
    return route


def _score_options(
    candidate: Candidate,
    best: dict[str, Any] | None,
    options: Sequence[dict[str, Any]],
    ring_options: Mapping[str, dict[str, Any]],
    option_hourly: Callable[[dict[str, Any]], float | None],
    *,
    target_refused: bool = False,
) -> None:
    """Mérites par heure de chaque cible du système, chacune à son débit : ce que le score lui donnerait si elle était
    retenue (`option_hourly`, la même chaîne : le hotspot de sa marchandise, sa présence, tes sessions qui la visaient),
    la part de la soute que sa demande absorbe comprise. La ligne retenue vaut le score.
    Le débit mesuré est un plafond, même pour un minerai plus fréquent (`score._plain_presence`)."""
    by_key = {_sale_key(o): o for o in options}
    identities: dict[tuple[str, str, str, str], set[Any]] = {}
    for option in options:
        market_id = option.get("market_id")
        identities.setdefault(_sale_key(option), set()).add(market_id if type(market_id) is int else None)
    retained = _sale_key(best) if best is not None else None
    values: dict[tuple[str, str, str, str], float | None] = {}
    decision_available = _mining_receipt_admits_decision(candidate.evidence, candidate.merits_per_hour_est)

    def value(option: dict[str, Any]) -> float | None:
        key = _sale_key(option)
        market_id = option.get("market_id")
        known_ids = {item for item in identities.get(key, set()) if type(item) is int and item > 0}
        if (
            key not in by_key
            or len(known_ids) > 1
            or (type(market_id) is int and market_id > 0 and known_ids and market_id not in known_ids)
        ):
            return None
        if key not in values:
            if key == retained:
                values[key] = candidate.merits_per_hour_est if decision_available else None
            else:
                source = by_key.get(key, option)
                values[key] = (
                    option_hourly(source)
                    if source.get("usable") is not False
                    and source.get("merits_per_ton") is not None
                    and not source.get("method_unknown")
                    else None
                )
        return values[key]

    for pool in (candidate.alternatives, *(entry.get("options") or [] for entry in ring_options.values())):
        for option in pool:
            option["merits_per_hour"] = None if target_refused else value(option)
            option["rate_admitted"] = option["merits_per_hour"] is not None
            if _ground(option):
                source = best if _sale_key(option) == retained else by_key.get(_sale_key(option))
                if option["rate_admitted"] and source and source.get("ground_placement"):
                    option["ground_placement"] = source["ground_placement"].copy()
                elif not option["rate_admitted"]:
                    option.pop("ground_placement", None)


def _source_label(source: str | None) -> str:
    return {
        "journal": prose.text(N_("toi")),
        "eddn": "EDDN",
        "spansh": "Spansh",
        "ardent": "Ardent",
        "note": prose.text(N_("ta note")),
    }.get(source or "", source or "?")


def _drop_advice(
    best: dict[str, Any],
    ring_options: Mapping[str, dict[str, Any]],
    ring_details: list[dict[str, Any]],
    sites: list[dict[str, Any]],
    system_name: str,
    rules: GameRules | None = None,
    scale: float = 1.0,
) -> str | None:
    """Où aller : l'anneau de la meilleure option (hotspot d'abord, RES en bonus de fragments), pas les anneaux qui
    paient moins, même avec un RES plus fort. `scale` : le multiplicateur de pénalités du système, que les mérites par
    tonne d'une option ne portent pas (la loi est celle du niveau sans pénalité)."""
    target = best.get("site")
    if not target:
        return None
    classes = {r["ring"]: r.get("class") for r in ring_details if r.get("ring")}
    by_ring = {s["ring"]: s for s in sites if s.get("ring")}

    def ring_res(ring: str) -> str:
        site = by_ring.get(ring)
        if site is None or (not site.get("res_class") and not site.get("no_res")):
            return prose.text(N_("sans RES connu"))
        if site.get("no_res"):
            return prose.text(N_("sans RES (ta note)"))
        level = site["res_class"]
        kinds = {s.get("kind") for s in site.get("sources") or []}
        how = (
            prose.text(N_("droppé"))
            if "drop" in kinds
            else prose.text(N_("noté"))
            if "note" in kinds
            else prose.text(N_("listé"))
        )
        text = prose.text(N_("{0} {1}"), _rank_native(res_text(level), ""), _rank_native(how, ""))
        bonus = rules.res_yield.get(level) if rules is not None else None
        if bonus:
            if prose.is_structured():
                text = prose.add(text, prose.text(N_(", +{0} de fragments"), _rank_native(bonus, ".0%")))
            else:
                text += prose.text(N_(", +{0} de fragments"), _rank_native(bonus, ".0%"))
        return text

    def describe(ring: str) -> str:
        klass = ring_class_text(classes.get(ring))
        return prose.text(
            N_("{0} ({1}, {2})"),
            _rank_native(body_short(ring, system_name) or ring),
            _rank_native(klass),
            _rank_native(ring_res(ring)),
        )

    text = prose.text(N_("viser {0}"), _rank_native(describe(target), ""))
    if best.get("hotspot"):
        if prose.is_structured():
            text = prose.add(
                text, prose.text(N_(", hotspot {0}"), _rank_native(prose.term("commodity", best["commodity"]), ""))
            )
        else:
            text += prose.text(N_(", hotspot {0}"), _rank_native(prose.term("commodity", best["commodity"]), ""))
    others: list[str] = []
    for site, entry in ring_options.items():
        if site == target or entry.get("kind") != "ring":
            continue
        klass = ring_class_text(classes.get(site))
        usable = next((o for o in entry["options"] if o["usable"]), None)
        head = (
            _rank_native(body_short(site, system_name) or site, ""),
            _rank_native(klass, ""),
            _rank_native(ring_res(site), ""),
        )
        if usable is not None and usable.get("merits_per_ton") is not None:
            others.append(
                prose.plural_text(
                    Nn_("{0} ({1}, {2} : {3} {4} mérites/t seulement)", "{0} ({1}, {2} : {3} {4} mérites/t seulement)"),
                    prose.count_ref(4),
                    *head,
                    _rank_native(prose.term("commodity", usable["commodity"]), ""),
                    _rank_native(usable["merits_per_ton"] * scale, ".0f"),
                )
            )
        else:
            others.append(prose.text(N_("{0} ({1}, {2} : rien à vendre)"), *head))
    if others:
        if prose.is_structured():
            text = prose.add(text, prose.text(N_(" ; pas {0}"), _rank_native(_joined(", ", others))))
        else:
            text += prose.text(N_(" ; pas {0}"), _rank_native(_joined(", ", others)))
    return text


def sale_plan(
    conn: sqlite3.Connection,
    address: int,
    hold: Mapping[str, int] | None,
    settings: Settings,
    rules: GameRules,
    candidate: Candidate,
    now: datetime,
    calibration: scoring.Calibration | None = None,
    mined_here: Mapping[str, int] | None = None,
    *,
    selection: market_selection.Snapshot | None = None,
) -> dict[str, Any] | None:
    """Où vendre chaque marchandise de ta soute dans ce système pour le plus de mérites.

    Une station par marchandise, à ton pad, pour toute la quantité vendable suivant les règles.
    Mérites d'après la loi des règles, recalée sur tes ventes dès qu'il y
    en a assez, bonus de ta puissance, vulnérabilité de la puissance visée et pénalités du système compris : le
    multiplicateur de pénalités est celui du score (mesuré ici, appris, indicatif ou supposé, `evidence` posée par
    l'évaluation). La loi étant celle du niveau sans pénalité, un plan sans lui promettait plus du double de ce qu'un
    système en Moderate / Very High paie.
    `mined_here` (tonnes extraites dans ce système, par marchandise) limite les tonnes qui rapportent des
    mérites : le reste, miné ailleurs, se vend sans. En acquisition, c'est l'inverse (règle du jeu, mesurée le
    02/10/2026) : le minerai extrait ici ne paie rien, celui d'un appui paie, à la loi mesurée de l'acquisition.
    """
    goods = {
        str(k): int(v) for k, v in (hold or {}).items() if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    if not goods:
        return None
    selection = selection if selection is not None else market_selection.load(conn)
    provenance = selection.facts(conn, address)
    required = PAD_RANK[settings.required_pad]
    fixed = _fixed_markets(_stations(conn, address), selection.excluded(address))
    eligible = {key: station for key, station in fixed.items() if PAD_RANK.get(station["max_pad"], 0) >= required}
    total_tons = sum(goods.values())
    if not eligible:
        excluded_only = any(
            s["max_pad"] in PAD_RANK and PAD_RANK[s["max_pad"]] >= required
            for s in _fixed_markets(_stations(conn, address), ()).values()
        )
        return {
            "items": [],
            "total_merits": 0,
            "total_tons": total_tons,
            "stations": [],
            "note": None if excluded_only else "aucune station à ton pad",
            "unavailable": "excluded" if excluded_only else "pad",
            "market_selection": provenance,
        }
    if calibration is None:
        calibration = scoring.calibrate(conn, rules, power=settings.power, include_market_facts=False)
    score_rules = rules.score
    own = score_rules.effect_law(candidate.pp_activity)
    if own is not None:
        # l'acquisition a sa loi mesurée (2 octobre 2026), bonus d'effet compris, sans pénalité
        coefficient: float | None = own
        source = scoring.law_text(score_rules, candidate.pp_activity)
    elif calibration.merits_coefficient is not None and calibration.merits_samples >= score_rules.min_samples:
        coefficient = calibration.merits_coefficient
        source = f"loi recalée sur {calibration.merits_samples} vente(s) appariée(s)"
    else:
        coefficient = score_rules.merits_coefficient
        source = "loi du fichier de règles"
    blocked = mining_block({"activity_scores": candidate.activity_scores})
    if candidate.status == "exclu":
        # Retain buyers for credit sales when the activity cannot earn merits here.
        coefficient, source = None, "système écarté : aucun mérite compté"
    elif blocked:
        # le minage ne paie rien ici (carrier forteresse, acquisition) : comme l'évaluation, aucun mérite compté
        coefficient, source = None, f"minage sans mérite ici ({blocked.removeprefix('⊘ ')})"
    raw_rules = replace(score_rules, merits_rounding=0)
    bonus = 0.0 if own is not None else candidate.bonus
    vulnerability = candidate.vulnerability * candidate.ethos
    # avantages d'escadron : celui de l'évaluation (evidence posée par elle), ajouté au nombre entier de mérites de la
    # vente, comme le jeu (D187) : 5 059 mérites en paient 5 564, pas floor(5 059,4 × 1,10) = 5 565
    advantage = float(((candidate.evidence or {}).get("squadron") or {}).get("merits") or 0.0)
    # pénalités du système : le multiplicateur du score, 1 quand il n'en compte pas
    vulnerability *= float(((candidate.merit_score or {}).get("penalty") or {}).get("value") or 1.0)
    rows = _DestinationMarkets(conn, fixed, rules, settings, now, None, commodities=goods).rows(eligible)
    by_commodity: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if (row["sell_price"] or 0) > 0:
            by_commodity.setdefault(row["commodity"], []).append(row)
    items: list[dict[str, Any]] = []
    acquisition = candidate.pp_activity == "acquisition"
    for commodity, tons in sorted(goods.items(), key=lambda kv: (-kv[1], kv[0])):
        if mined_here is None:
            merit_tons = tons
        elif acquisition:
            # en acquisition, c'est l'inverse : le minerai extrait ici ne paie rien, celui d'un appui paie
            merit_tons = max(0, tons - int(mined_here.get(commodity, 0)))
        else:
            merit_tons = min(tons, int(mined_here.get(commodity, 0)))
        options: list[dict[str, Any]] = []
        for row in by_commodity.get(commodity, []):
            station = eligible[int(row["market_id"])]
            demand = row["demand"]
            price = int(row["sell_price"] or 0)
            age = age_hours(now, confirmed_at(row))
            # toute la soute se vend au prix affiché, sauf si le fichier de règles dit que la demande la borne
            sellable = min(merit_tons, demand or 0) if rules.state_prices.demand_limits_sale else merit_tons
            merits = 0
            if coefficient is not None and sellable > 0:
                base = math.floor(
                    scoring.merits_of_sale(raw_rules, coefficient, float(price * sellable))
                    * (1.0 + bonus)
                    * vulnerability
                    + CONVERSION_EPSILON
                )
                merits = int(merits_with_advantage(base, advantage))
            options.append(
                {
                    "station": station["station_name"],
                    "pad": station["max_pad"],
                    "dist_ls": station["dist_from_star_ls"],
                    "station_type": station["station_type"],
                    "body": body_short(station["body_name"], candidate.system_name),
                    "sell_price": price,
                    "demand": demand,
                    "sellable": sellable,
                    "merits": merits,
                    "observed_at": row["observed_at"],
                    "source": row["source"],
                    "fresh": age is not None and 0 <= age <= settings.market_max_age_hours,
                    "market_id": row["market_id"],
                    "direct_price": row["direct_price"],
                    "confirmed_at": confirmed_at(row),
                    "sibling_price": row.get("sibling_price"),
                    "state_price": row.get("state_price"),
                    "price_decay": row.get("price_decay"),
                }
            )
        options.sort(
            key=lambda o: (-o["merits"], -o["sell_price"], not o["fresh"], bool(o["sibling_price"]), o["station"] or "")
        )
        best = options[0] if options else None
        items.append(
            {
                "commodity": commodity,
                "tons": tons,
                "best": best,
                "leftover": merit_tons - best["sellable"] if best else merit_tons,
                "foreign": tons - merit_tons,
                "alternatives": options[1:3],
            }
        )
    total = sum(item["best"]["merits"] for item in items if item["best"])
    stations = sorted({item["best"]["station"] for item in items if item["best"] and item["best"]["station"]})
    return {
        "items": items,
        "market_selection": provenance,
        "total_merits": total,
        "total_tons": total_tons,
        "stations": stations,
        "source": source,
        "bonus": bonus,
    }


def verdict(
    c: Mapping[str, Any],
    here: str | None,
    prospected: int,
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    commodity_text: Callable[[Any], str] | None = None,
) -> dict[str, Any] | None:
    """Describe the existing ring decision in an explicitly received context.

    The optional commodity renderer receives only an already selected key. It is
    ignored without Lang; the legacy raw French detail and global status remain.
    """
    evidence = c.get("evidence") or {}
    rings = evidence.get("ring_options") or {}
    if not here or not rings:
        return None
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    literal = lang.tr if lang is not None else lambda template: template
    system_name = c.get("system_name")
    key = ring_key(here, system_name)
    here_entry = next((e for site, e in rings.items() if ring_key(site, system_name) == key), None)
    here_best = next((o for o in (here_entry or {}).get("options") or [] if o["usable"]), None)
    elsewhere = [
        (site, o)
        for site, e in rings.items()
        if ring_key(site, system_name) != key
        for o in e.get("options") or []
        if o["usable"]
    ]
    best_else = max(
        elsewhere, key=lambda pair: (pair[1].get("merits_per_ton") or 0.0, pair[1].get("sell_price") or 0), default=None
    )
    verification = rules.verification
    short_here = body_short(here, system_name) or here
    # This multiplier describes rates; it never changes the ring selection.
    scale = float(((c.get("merit_score") or {}).get("penalty") or {}).get("value") or 1.0)

    def describe(option: dict[str, Any], site: str) -> str:
        if lang is None:
            text = terms.term("commodity", option["commodity"])
        else:
            text = (
                commodity_text(option["commodity"])
                if commodity_text is not None
                else terms.term("commodity", option["commodity"], code)
            )
        if option.get("merits_per_ton") is not None:
            text += literal(N_(" {0} mérites/t")).format(f"{option['merits_per_ton'] * scale:.0f}")
        text += literal(N_(" sur {0}")).format(body_short(site, system_name) or site)
        if option.get("measured"):
            share = option.get("share")
            if share is None:
                tag = literal(N_("mesuré"))
            else:
                percent = f"{share:.0%}" if lang is None else lang.pct(share, digits=0)
                tag = literal(N_("mesuré {0}")).format(percent)
        elif option.get("hotspot"):
            tag = literal(N_("hotspot"))
        else:
            tag = literal(N_("a priori"))
        return literal(N_("{0} ({1}, {2})")).format(text, tag, option.get("station") or "?")

    def result(state: str, detail: str, mine: dict[str, Any] | None, other: dict[str, Any] | None) -> dict[str, Any]:
        key = RING_VERDICT_KEYS[state]
        word = status_label(key) if lang is None else status_label(key, ui_lang=lang)
        text = literal(N_("{0} : {1}")).format(word, detail)
        return {"state": state, "key": key, "text": text, "detail": detail, "here": mine, "elsewhere": other}

    if here_best is None:
        weak = (here_entry or {}).get("weak")
        source = evidence.get("acquisition_source") or {}
        if weak:
            why = literal(N_("teneur mesurée trop faible ({0})")).format(weak)
        elif source and here_entry is None:
            why = literal(N_("le minerai extrait ici ne paie rien en acquisition, il vient de {0}")).format(
                source.get("name") or "?"
            )
        else:
            why = literal(N_("rien à vendre depuis cet anneau avec les méthodes évaluées"))
        detail = literal(N_("{0}, {1}")).format(short_here, why)
        if best_else is not None:
            detail += literal(N_(" ; mieux : {0}")).format(describe(best_else[1], best_else[0]))
        return result("next", detail, None, best_else[1] if best_else else None)
    here_value = float(here_best.get("merits_per_ton") or 0.0)
    else_value = float(best_else[1].get("merits_per_ton") or 0.0) if best_else else 0.0
    if best_else is not None and here_value and else_value >= here_value * (1.0 + verification.next_margin):
        detail = literal(N_("ici {0} ; mieux : {1}")).format(
            describe(here_best, here), describe(best_else[1], best_else[0])
        )
        return result("next", detail, here_best, best_else[1])
    detail = literal(N_("{0}, meilleure option du système")).format(describe(here_best, here))
    if prospected > 0:
        detail += (
            N_(" ; {0} prospection(s) dans cette session").format(prospected)
            if lang is None
            else lang.ntr(
                *Nn_(" ; {0} prospection dans cette session", " ; {0} prospections dans cette session"), prospected
            ).format(prospected)
        )
    return result("stay", detail, here_best, best_else[1] if best_else else None)


def _ring_record(key: str | None, hotspots_by_ring: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Return the ring's hotspot survey, or the body survey and its key when no ring on this body has its own
    survey. Preserve an explicitly surveyed empty ring. Counting a body survey alongside ring surveys would
    duplicate hotspots.
    """
    if not key:
        return None, None
    own = hotspots_by_ring.get(key)
    if own is not None:
        return own, None
    body = key.rsplit(" ", 1)[0] if " " in key else None
    if not body or body not in hotspots_by_ring:
        return None, None
    if any(
        other.rpartition(" ")[0] == body and rec.get("scope", "ring") == "ring"
        for other, rec in hotspots_by_ring.items()
    ):
        return None, None  # les anneaux de ce corps ont leurs relevés : celui du corps les double
    return hotspots_by_ring[body], body


def _named_hotspots(rules, by_ring, sites):
    """Minerals with a named hotspot in the catalogue or in this system's evidence."""
    named = set(rules.hotspots)
    for record in by_ring.values():
        named.update(item for item, count in (record.get("signals") or {}).items() if type(count) is int and count > 0)
    for site in sites:
        named.update(source.get("material") for source in site.get("sources") or ())
    return named


def laser_hotspot_status(commodity, ring_key, by_ring, sites=(), *, any_hotspot=False) -> str:
    """Qualify a hotspot on this ring only. Legacy and body-level records cannot prove absence."""
    if not ring_key:
        return "unknown"
    record = by_ring.get(ring_key) or {}
    coverage = record.get("coverage")
    if coverage == "conflicting":
        return "unknown"
    signals = record.get("signals") if record.get("scope", "ring") == "ring" else None
    if isinstance(signals, Mapping):
        counts = (
            (v for k, v in signals.items() if k in MINEABLE_COMMODITIES) if any_hotspot else (signals.get(commodity),)
        )
        if any(type(count) is int and count > 0 for count in counts):
            return "confirmed"
    noted = any(
        source.get("kind") in {"note", "catalog"}
        and (source.get("material") in MINEABLE_COMMODITIES if any_hotspot else source.get("material") == commodity)
        for site in sites
        if site.get("key") == ring_key
        for source in site.get("sources") or ()
    )
    if coverage == "complete" and isinstance(signals, Mapping):
        return "unknown" if noted else "absent"
    return "confirmed" if noted else "unknown"


def _hotspot_presence(rules, commodity, ring_class, plain, gain, share):
    """Apply the measured hotspot gain or floor, weighted by the body's evidence when needed."""
    if gain is not None and plain is not None:
        learned = _rounded_product(float(plain), float(gain), 4)
        prior = min(1.0, learned) if learned is not None else None
    else:
        floor = rules.hotspot_prior(ring_class, commodity)
        prior = max(plain or 0.0, floor) if floor is not None else plain
    if share is None or share >= 1.0 or prior is None:
        return prior
    if plain is None:
        return None
    outside = Fraction.from_float(float(plain))
    exact = outside + Fraction.from_float(float(share)) * (Fraction.from_float(float(prior)) - outside)
    rounded = round(float(exact), 4)
    return None if exact > 0 and rounded == 0 else rounded


def _laser_uses_hotspot(ring, status, named):
    return named and (
        status == "confirmed"
        or bool(ring.get("hotspot_body") and not ring.get("hotspot_shared") and ring.get("hotspot_share") is not None)
    )


def _survey_excludes_targets(commodities, rings, sites, by_ring, rules):
    """Prove absence for every selected laser target, independently of the market."""
    if not by_ring or not commodities:
        return False
    local = [ring for ring in rings if ring["kind"] == "ring"]
    if not local or any(not ring.get("class") or not ring.get("key") for ring in local):
        return False
    if any(site.get("ring") and not is_belt(site["ring"]) and not site.get("class") for site in sites):
        return False
    named = _named_hotspots(rules, by_ring, sites)
    for mineral in commodities:
        classes = rules.asteroid.get(mineral, {})
        compatible = [r["key"] for r in local if "laser" in classes.get(r["class"], ())]
        if not compatible or any(
            laser_hotspot_status(mineral, key, by_ring, sites, any_hotspot=mineral not in named) != "absent"
            for key in compatible
        ):
            return False
    return True


def _laser_sites(commodity, rings, sites_by_key, by_ring, rules, named, gain, trip_rings):
    """Keep the best survey and alternative rings with a measured trip to the destination."""
    best_rank, best, status = None, None, None
    alternatives = {}
    classes = {c for c, methods in rules.asteroid[commodity].items() if "laser" in methods}
    tied = []
    for ring in rings:
        key = ring.get("key")
        if not key or ring.get("class") not in classes:
            continue
        state = laser_hotspot_status(commodity, key, by_ring, (sites_by_key.get(key, {}),), any_hotspot=not named)
        record, body_key = _ring_record(key, by_ring)
        count = ((record or {}).get("signals") or {}).get(commodity, 0)
        hint = bool(body_key and count and (record or {}).get("coverage") != "conflicting")
        if hint and state == "unknown":
            ring = _body_hotspot_ring(ring, body_key, commodity, rings, classes, rules)
        abundance = rules.frequency_of(commodity, ring["class"])
        share = ring.get("hotspot_share")
        uses_hotspot = _laser_uses_hotspot(ring, state, named)
        if uses_hotspot:
            abundance = _hotspot_presence(rules, commodity, ring["class"], abundance, gain, share)
        rank = (
            {"confirmed": 2, "unknown": 1, "absent": 0}[state],
            abundance if abundance is not None else -1.0,
            share if uses_hotspot and share is not None else 0.0,
            hint and share != 0.0,
            bool(sites_by_key.get(key, {}).get("res_class")),
            count if state == "confirmed" else 0,
        )
        if key in trip_rings and state != "absent":
            alternatives[key] = ring, state
        if best_rank is None or rank > best_rank:
            best_rank, best, status = rank, ring, state
            tied = [ring["ring"]]
        elif rank == best_rank and state == "unknown":
            tied.append(ring["ring"])
    if status == "unknown" and len(tied) > 1:
        best = {**best, "laser_check_rings": list(dict.fromkeys(tied))}
    if best is None:
        return ()
    alternatives.pop(best["key"], None)
    return ((best, status), *alternatives.values())


def _hotspot_ring(
    commodity: str,
    classes_ok: tuple[str, ...],
    rings: list[dict[str, Any]],
    hotspots_by_ring: dict[str, Any],
    sites: list[dict[str, Any]],
    rules: GameRules,
    methods: frozenset[str],
) -> dict[str, Any] | None:
    """Anneau planétaire du système, de classe compatible, qui porte un hotspot relevé de la marchandise ; à
    plusieurs, celui qui porte aussi un RES, puis un relevé d'anneau avant un relevé de corps, puis celui qui a le
    plus de hotspots de la marchandise.

    Un hotspot relevé par corps (Spansh) va à l'anneau compatible de ce corps, mais c'est une hypothèse :
    `hotspot_body` le dit, `hotspot_share` donne la part mesurée des hotspots de cette marchandise qui
    tombent sur cette classe d'anneau (table `hotspot_rings.toml`), et `hotspot_shared` signale que
    plusieurs anneaux du corps pourraient le porter. À confirmer au scanner de surface sur place.
    """
    with_res = {s["key"] for s in sites or [] if s.get("res_class") and s.get("key")}
    best: tuple[tuple[bool, bool, bool, int], dict[str, Any], str | None] | None = None
    for ring in rings:
        key = ring.get("key")
        if ring.get("kind") != "ring" or not key or ring.get("class") not in classes_ok:
            continue
        record, body = _ring_record(key, hotspots_by_ring)
        count = int(((record or {}).get("signals") or {}).get(commodity) or 0)
        if not count:
            continue
        confirmed = bool(methods.intersection(rules.confirmed_methods(commodity, ring["class"])))
        rank = (confirmed, key in with_res, body is None, count)
        if best is None or rank > best[0]:
            best = (rank, ring, body)
    if best is None:
        return None
    _rank, ring, body = best
    if body is None:
        return ring
    return _body_hotspot_ring(ring, body, commodity, rings, classes_ok, rules)


def _body_hotspot_ring(ring, body, commodity, rings, classes_ok, rules):
    siblings = [r for r in rings if r.get("kind") == "ring" and str(r.get("key") or "").rpartition(" ")[0] == body]
    classes = [r.get("class") for r in siblings]
    share = (
        rules.hotspot_rings.share(commodity, ring.get("class"), classes) if rules is not None and all(classes) else None
    )
    return {
        **ring,
        "hotspot_body": body,
        "hotspot_shared": sum(1 for r in siblings if r.get("class") in classes_ok) > 1,
        "hotspot_share": share,
        "body_classes": [c for c in classes if c],
    }


def _site_method(commodity: str, ring_class: str | None, methods: frozenset[str], rules: GameRules) -> str | None:
    """Select an enabled mining method documented for this commodity and ring class."""
    available = rules.asteroid.get(commodity, {}).get(ring_class or "", ())
    confirmed = rules.confirmed_methods(commodity, ring_class)
    return next((m for m in (*confirmed, *available) if m in methods), None)


def _preferred_site(sites, eligible, commodity, methods, rules):
    """Prefer a site with an attested extraction method, preserving the existing site order for ties."""
    return max(
        (site for site in sites if site.get("class") in eligible),
        key=lambda site: bool(methods.intersection(rules.confirmed_methods(commodity, site["class"]))),
        default=None,
    )


def _asteroid_targets(
    commodity,
    entry,
    methods,
    rings,
    sites,
    sites_by_key,
    by_ring,
    rules,
    named,
    gain=None,
    trip_rings=frozenset(),
):
    """Keep independent laser routes alongside any viable non-laser plan."""
    if entry is None:
        return ()
    targets = []
    for method in ASTEROID_METHODS:
        if method not in methods:
            continue
        classes = tuple(c for c in entry[0] if method in rules.asteroid[commodity].get(c, ()))
        if not classes:
            continue
        enabled = frozenset({method})
        plan = (classes, method)
        if method == "laser":
            laser_sites = _laser_sites(commodity, rings, sites_by_key, by_ring, rules, named, gain, trip_rings)
            if laser_sites:
                targets.extend(
                    (plan, enabled, ring, _laser_uses_hotspot(ring, status, named), status)
                    for ring, status in laser_sites
                )
                continue
        spot = _hotspot_ring(commodity, classes, rings, by_ring, sites, rules, enabled)
        site = spot or _preferred_site((*sites, *rings), classes, commodity, enabled, rules)
        targets.append((plan, enabled, site, bool(spot), None))
        if spot is not None and method not in rules.confirmed_methods(commodity, spot.get("class")):
            other = _preferred_site((*sites, *rings), classes, commodity, enabled, rules)
            if other is not None and method in rules.confirmed_methods(commodity, other.get("class")):
                targets.append((plan, enabled, other, False, None))
    return targets


def _fixed_markets(stations, excluded):
    """Both landing and corroboration require a fixed, open and permitted station."""
    fixed = {}
    for station in stations:
        facts = dict(station) if isinstance(station, sqlite3.Row) else station
        market_id = facts.get("market_id")
        if (
            not market_id
            or market_id in excluded
            or facts.get("status") in DAMAGED_STATION_STATES
            or facts.get("is_carrier")
            or facts.get("is_stronghold_carrier")
            or any(classify_station(facts.get("station_type"), facts.get("station_name"), market_id=market_id))
        ):
            continue
        fixed[int(market_id)] = station
    return fixed


class _DestinationMarkets:
    """Receive and adjust a system's offers once; filter landing pads independently for each outfit."""

    def __init__(self, conn, stations, rules, settings, now, means, *, commodities=None):
        self.conn, self.rules, self.settings, self.now, self.means = conn, rules, settings, now, means
        self.stations = stations
        self.adjusted = None
        self.quotes = {}
        self.templates = {}
        self.raw = []
        if stations:
            placeholders = ", ".join("?" for _ in stations)
            query = (
                "SELECT market_id, commodity, sell_price, demand, demand_bracket, observed_at,"
                " last_confirmed_at, source FROM market_observations WHERE is_latest = 1"
                f" AND market_id IN ({placeholders})"
            )
            params = list(stations)
            if commodities:
                query += " AND commodity IN (" + ", ".join("?" for _ in commodities) + ")"
                params.extend(commodities)
            observed = conn.execute(query, params).fetchall()
            self.observed_ports = {row["market_id"] for row in observed}
            if commodities is None:
                # Only mined goods can contribute a sale or a sister-port quote for
                # that sale. Keep evidence of a documented market even without one.
                observed = [
                    row for row in observed if row["commodity"] in rules.asteroid or row["commodity"] in rules.planetary
                ]
            self.raw = _adjust_demand(
                observed,
                repo.own_sales_since(conn, list(stations), iso_utc(now - timedelta(hours=OWN_SALES_HOURS))),
                now,
                rules.state_prices.demand_refill_minutes,
            )
        else:
            self.observed_ports = set()
        self._buyers = None

    def has_buyer(self, ports, commodities):
        if self._buyers is None:
            # State and sister-port adjustments never create a buy order or renew
            # its timestamp. Only comparisons need this preliminary admission.
            self._buyers = {}
            for row in self.raw:
                if (row["sell_price"] or 0) > 0:
                    self._buyers.setdefault(row["market_id"], set()).add(row["commodity"])
        return any(not commodities.isdisjoint(self._buyers.get(port, ())) for port in ports)

    def rows(self, stations):
        if self.adjusted is None:
            self.adjusted = {}
            if self.raw:
                rows = [dict(row) for row in self.raw]
                _apply_state_prices(
                    rows,
                    self.stations,
                    self.rules,
                    self.means if self.means is not None else price_means(self.conn, self.rules),
                    self.now,
                    self.settings.market_max_age_hours,
                    self.conn,
                )
                for row in rows:
                    self.adjusted.setdefault(row["market_id"], []).append(row)
        return [row for market_id in stations for row in self.adjusted.get(market_id, ())]

    def quote(self, row):
        # Adjusted rows stay alive for this destination. Distinct observations keep distinct receipts.
        key = id(row)
        if key not in self.quotes:
            self.quotes[key] = _market_quote(
                row, self.stations[row["market_id"]], self.now, self.settings.market_max_age_hours
            )
        return self.quotes[key]


def _market_options(
    conn: sqlite3.Connection,
    stations: list[sqlite3.Row],
    settings: Settings,
    rules: GameRules,
    site_rings: list[dict[str, Any]],
    fallback_classes: list[str],
    now: datetime,
    allowed: frozenset[str] | None,
    goals: Goals,
    system_name: str,
    prospecting: dict[str, dict[str, Any]] | None = None,
    hotspots_by_ring: dict[str, Any] | None = None,
    methods: frozenset[str] = frozenset({"laser"}),
    bodies: list[dict[str, Any]] | None = None,
    rings: list[dict[str, Any]] | None = None,
    capacity: int | None = None,
    hotspot_gain: Mapping[str, float] | None = None,
    means: Mapping[str, int] | None = None,
    excluded: frozenset[int] = frozenset(),
    role_contexts: Mapping[str, ship_roles.RoleEvaluationContext] | None = None,
    unknown_sites: bool = False,
    role_metadata_cache: dict[int, _MarketRole] | None = None,
    markets: _DestinationMarkets | None = None,
    extraction_address: int | None = None,
    trip_rings: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], bool, list[dict[str, Any]]]:
    """Ordres d'achat par station accessible.

    Renvoie (options triées, données de marché présentes, options écartées car incompatibles avec le site). Pour
    les méthodes d'astéroïdes, la compatibilité se juge sur les anneaux de site de classe connue, sinon sur les
    anneaux planétaires du système ; pour le minage planétaire, sur les corps posables de classe connue. Sans
    prospection, l'a priori d'abondance de la table communautaire (part des astéroïdes contenant la marchandise
    hors hotspot, par classe d'anneau) sert à ordonner les options. Un hotspot relevé de la marchandise sur un
    anneau compatible du système (`rings`) désigne l'anneau du site, qu'il porte un RES ou non (le RES n'est
    qu'un bonus de fragments), et relève cet a priori au plancher `GameRules.hotspot_prior` ; il ne remplace
    jamais une mesure faite par toi. Sans hotspot, l'anneau du RES compatible fait le site. Un prix relevé avant le
    dernier état connu de la faction de sa station compte pour le prix que cet état promet (`state_price`).
    """
    required = (
        min((PAD_RANK[pad] for pad in _calculation_pads(role_contexts)), default=0)
        if role_contexts
        else PAD_RANK[settings.required_pad]
    )
    if role_contexts and any(
        ctx.role.field("pad").value is None
        for key, ctx in role_contexts.items()
        if key in ("ring_mining", "planetary_mining")
    ):
        required = 0  # Keep dated quotes visible; each unknown role remains inadmissible.
    ring_context = role_contexts.get("ring_mining") if role_contexts else None
    ground_context = role_contexts.get("planetary_mining") if role_contexts else None
    ring_capacity = ship_role_reader.effective_capacity(ring_context) if ring_context is not None else capacity
    ground_capacity = ship_role_reader.effective_capacity(ground_context) if ground_context is not None else capacity
    # A comparison has one extraction family. Only landing depends on its pad.
    if markets is not None and extraction_address is not None:
        own = ground_context if methods == {"planetary"} else ring_context
        if own is not None:
            required = PAD_RANK.get(ship_role_reader.effective_pad(own), 0)
    fixed = markets.stations if markets is not None else _fixed_markets(stations, excluded)
    eligible = {
        key: station
        for key, station in fixed.items()
        if station["max_pad"] in PAD_RANK and PAD_RANK[station["max_pad"]] >= required
    }
    if not eligible:
        return [], False, []
    template_key = None
    if markets is not None and extraction_address is not None:
        pads = frozenset(station["max_pad"] for station in eligible.values())

        def admission(context, hold, family_methods):
            role = _market_role(context, rules, role_metadata_cache)
            capacity_key = hold if rules.state_prices.demand_limits_sale else bool(hold is not None and hold > 0)
            return capacity_key, (role.pads & pads, role.methods & family_methods) if role else None

        ring_methods = methods.intersection(ASTEROID_METHODS)
        template_key = (
            extraction_address,
            trip_rings,
            frozenset(eligible),
            methods,
            allowed,
            tuple(sorted((hotspot_gain or {}).items())),
            admission(ring_context, ring_capacity, ring_methods) if ring_methods else None,
            admission(ground_context, ground_capacity, {"planetary"}) if "planetary" in methods else None,
        )
        if template_key in markets.templates:
            templates, has_rows, refused = markets.templates[template_key]
            metadata = {
                ground: _role_metadata(role)
                for ground, role in ((False, ring_context), (True, ground_context))
                if role is not None
            }

            def owned(option):
                ground = _ground(option)
                if ground not in metadata:
                    return option.copy()
                return {
                    **option,
                    "role_context": metadata[ground],
                    "capacity": ground_capacity if ground else ring_capacity,
                }

            return [owned(item) for item in templates], has_rows, [owned(item) for item in refused]
    if markets is None:
        markets = _DestinationMarkets(conn, fixed, rules, settings, now, means)
    rows = markets.rows(eligible)
    has_market_data = not markets.observed_ports.isdisjoint(eligible)
    options: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    rearm_by_market = {
        market_id: rules.drones.sells_drones(_services(eligible[market_id]))
        for market_id in {int(row["market_id"]) for row in rows}
    }
    table = rules.entries(methods)
    by_ring = hotspots_by_ring or {}
    search_rings = [ring for ring in rings or () if ring.get("kind") == "ring"]
    ring_keys = {ring.get("key") for ring in search_rings}
    search_rings.extend({**site, "kind": "ring"} for site in site_rings if site.get("key") not in ring_keys)
    sites_by_key = {site["key"]: site for site in site_rings if site.get("key")}
    unknown_ring = unknown_sites or any(not ring.get("class") for ring in search_rings)
    named_hotspots = _named_hotspots(rules, by_ring, site_rings)
    asteroid_targets = {}
    incompatible_reasons = {}
    planetary = rules.planetary if "planetary" in methods else {}
    known_bodies = [b for b in bodies or [] if b.get("class")]
    ground_bodies: dict[str, list[dict[str, Any] | None]] = {}
    body_labels = _body_labels(sorted({b["class"] for b in known_bodies}))
    body_reason_group = object() if prose.is_structured() else None
    for row in rows:
        commodity = row["commodity"]
        if allowed is not None and commodity not in allowed:
            continue
        market_id = int(row["market_id"])
        station = eligible[market_id]
        if commodity not in asteroid_targets:
            asteroid_targets[commodity] = _asteroid_targets(
                commodity,
                table.get(commodity),
                methods,
                search_rings,
                site_rings,
                sites_by_key,
                by_ring,
                rules,
                commodity in named_hotspots,
                (hotspot_gain or {}).get(commodity),
                trip_rings,
            )
        for entry, option_methods, spot, hotspot, laser_status in asteroid_targets[commodity]:
            rings_ok, method = entry
            compatible: bool | None = None
            site_name: str | None = None
            match: dict[str, Any] | None = None
            prior: float | None = None
            # un hotspot relevé de la marchandise désigne l'anneau, RES ou pas (le RES n'est qu'un bonus de
            # fragments) ; à défaut, l'anneau du RES compatible, sinon les classes d'anneaux du système
            if spot is not None:
                site_name, spot_class, compatible = spot["ring"], spot["class"], True
                method = _site_method(commodity, spot_class, option_methods, rules)
                prior = rules.frequency_of(commodity, spot["class"])
                prospect, _ = (
                    _site_evidence(commodity, spot, prospecting or {}, hotspots_by_ring or {}, method)
                    if method is not None
                    else (None, False)
                )
            else:
                if site_rings:
                    match = _preferred_site(site_rings, rings_ok, commodity, option_methods, rules)
                    compatible = True if match is not None else (None if unknown_ring else False)
                    if match is not None:
                        site_name = match["ring"]
                        method = _site_method(commodity, match["class"], option_methods, rules)
                        prior = rules.frequency_of(commodity, match["class"])
                    elif unknown_ring:
                        method = None
                elif fallback_classes:
                    classes_ok = [c for c in fallback_classes if c in rings_ok]
                    compatible = True if classes_ok else (None if unknown_ring else False)
                    known_methods = {_site_method(commodity, c, option_methods, rules) for c in classes_ok}
                    if classes_ok:
                        method = next(iter(known_methods)) if len(known_methods) == 1 and not unknown_ring else None
                    elif unknown_ring:
                        method = None
                    priors = [p for p in (rules.frequency_of(commodity, c) for c in classes_ok) if p is not None]
                    prior = max(priors) if priors else None
                else:
                    method = None
                prospect, hotspot = (
                    _site_evidence(commodity, match, prospecting or {}, hotspots_by_ring or {}, method)
                    if method is not None
                    else (None, False)
                )
                spot_class = match["class"] if match is not None else None
            if method != "laser":
                prior = None
            elif hotspot:
                prior = _hotspot_presence(
                    rules,
                    commodity,
                    spot_class,
                    prior,
                    (hotspot_gain or {}).get(commodity),
                    (spot or {}).get("hotspot_share"),
                )
            option = _option_row(
                markets.quote(row),
                settings,
                goals,
                system_name,
                method=method,
                compatible=compatible,
                site=site_name,
                prospect=prospect,
                hotspot=hotspot,
                prior=prior,
                capacity=ring_capacity,
                demand_limits_sale=rules.state_prices.demand_limits_sale,
            )
            # la classe de l'anneau du site : le débit d'un hotspot se lit pour sa marchandise et sa classe (D195)
            option["site_class"] = spot_class
            if (
                prior is not None
                and method == "laser"
                and not rules.frequency
                and not (hotspot_gain or {}).get(commodity)
            ):
                option["prior_measured_at"] = rules.measured_priors.measured
            if method == "laser":
                option["laser_hotspot_status"] = laser_status or "unknown"
                if spot and spot.get("laser_check_rings"):
                    option["laser_check_rings"] = spot["laser_check_rings"]
                if commodity not in named_hotspots:
                    option["any_hotspot"] = True
            classes_for_method = (
                (spot_class,) if spot_class else tuple(c for c in fallback_classes or () if c in rings_ok)
            )
            tool_uncertain = (
                method is not None
                and classes_for_method
                and not any(method in rules.confirmed_methods(commodity, c) for c in classes_for_method)
            )
            if tool_uncertain:
                option["unverified_method"] = method
            if method is None or tool_uncertain:
                option["method_unknown"] = True
                option["usable"] = False
                option["reason"] = prose.text(N_("site ou méthode de minage à confirmer"))
            _role_option(option, station, ring_context, rules, role_metadata_cache)
            # la station vend-elle des drones ? Une boucle d'acquisition y rachète les siens sans détour (02/10/2026)
            option["rearm"] = rearm_by_market[market_id]
            if not hotspot:
                # vue dans tes prospections de l'anneau : sa présence mesurée ramène son débit hors hotspot (D200)
                option["measured_presence"] = _measured_presence(
                    prospect, prior, rules.verification.prospect_min_asteroids
                )
            if not hotspot and prior is None and (method == "laser" or method is None and option_methods == {"laser"}):
                # classes d'anneaux inconnues, ou classe que ni la table ni tes mesures ne décrivent (D200 : les anneaux
                # rocheux, riches en métaux) : la marchandise n'est, au mieux, qu'à sa présence dans la classe où ta
                # méthode la prend le plus souvent ; elle ramène son débit hors hotspot (D195), sans classer l'option
                # sur un a priori qu'aucun anneau connu ne porte
                known = [f for f in (rules.frequency_of(commodity, c) for c in rings_ok) if f is not None]
                option["best_presence"] = max(known) if known else None
            if spot is not None and spot.get("hotspot_body"):
                option["hotspot_body"] = spot["hotspot_body"]
                option["hotspot_shared"] = bool(spot.get("hotspot_shared"))
                option["hotspot_share"] = spot.get("hotspot_share")
                option["body_classes"] = spot.get("body_classes")
            if method == "laser" and laser_status == "absent":
                option["coproduct_sale"] = option["usable"]
                option["usable"] = False
                option["reason"] = prose.text(N_("aucun hotspot compatible sur les anneaux cartographiés"))
                rejected.append(option)
                if unknown_ring:
                    options.append(
                        {
                            **option,
                            "method": None,
                            "method_unknown": True,
                            "site": None,
                            "site_class": None,
                            "ring_compatible": None,
                            "hotspot": False,
                            "laser_hotspot_status": "unknown",
                            "reason": prose.text(N_("site ou méthode de minage à confirmer")),
                            "prior": None,
                            "prior_index": None,
                        }
                    )
            elif compatible is False:
                reason_key = commodity, method, tuple(rings_ok)
                if reason_key not in incompatible_reasons:
                    incompatible_reasons[reason_key] = _incompatible_reason(
                        commodity, method, rings_ok, site_rings, fallback_classes, methods, rules
                    )
                option["reason"] = incompatible_reasons[reason_key]
                rejected.append(option)
            else:
                options.append(option)
        classes_ok = planetary.get(commodity)
        if classes_ok and commodity not in ground_bodies:
            compatible_bodies = [body for body in known_bodies if body["class"] in classes_ok]
            documented = [
                body
                for body in bodies or ()
                if commodity in (body.get("rigs_by_commodity") or {})
                or (body.get("refined") or {}).get(commodity)
                or commodity in (body.get("noted") or ())
            ]
            ground_bodies[commodity] = documented or compatible_bodies[:1] or [None]
        for body in ground_bodies.get(commodity, ()):
            option = _option_row(
                markets.quote(row),
                settings,
                goals,
                system_name,
                method="planetary",
                compatible=True if body else False if known_bodies else None,
                site=str(body["short"]) if body else None,
                prospect=None,
                hotspot=False,
                prior=None,
                capacity=ground_capacity,
                demand_limits_sale=rules.state_prices.demand_limits_sale,
            )
            option["body"] = body
            _role_option(option, station, ground_context, rules, role_metadata_cache)
            option["ground_tons"] = int(((body or {}).get("refined") or {}).get(commodity, 0))
            option["ground_noted"] = commodity in ((body or {}).get("noted") or ())
            counts = (body or {}).get("rigs_by_commodity") or {}
            if commodity in counts:
                option["ground_harvested"] = True
                if counts[commodity]:
                    option["ground_rigs"] = counts[commodity]
            option["rearm"] = rearm_by_market[market_id]
            if known_bodies and body is None:
                option["reason"] = prose.text(N_("corps posables {0}"), _rank_native(body_labels, ""))
                if prose.is_structured():
                    option["reason"] = _RankReason(option["reason"], ("B", body_reason_group))
                rejected.append(option)
            else:
                options.append(option)
    options.sort(key=_option_rank)
    rejected.sort(key=lambda o: -(o["sell_price"] or 0))
    if template_key is not None:
        # Save pristine geometry and market facts before scoring annotates any option.
        markets.templates[template_key] = (
            [item.copy() for item in options],
            has_market_data,
            [item.copy() for item in rejected],
        )
    return options, has_market_data, rejected


PROOF_RANK = {"mesuré": 0, "note": 1, "liste": 2}  # la preuve la plus forte l'emporte


def _certain_overlaps(
    sites: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    ring_details: list[dict[str, Any]],
    hotspots_by_ring: dict[str, Any],
    rules: GameRules,
    system_name: str,
    prices: Mapping[str, int],
) -> list[dict[str, Any]]:
    """Return overlaps recorded in player notes or a community list.

    Prospecting events do not establish a count of distinct asteroids, and a
    RES and hotspot on the same ring do not by themselves establish overlap.
    """
    names = {r["key"]: r.get("ring") for r in ring_details if r.get("key")}
    found: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add(
        key: str | None,
        commodity: str | None,
        res_class: str | None,
        proof: str,
        ring: str | None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if not key or not commodity or not res_class:
            return
        current = found.get((key, commodity, res_class))
        if current is not None and PROOF_RANK[proof] >= PROOF_RANK[current["proof"]]:
            return
        signals = (hotspots_by_ring.get(key) or {}).get("signals") or {}
        found[(key, commodity, res_class)] = {
            "commodity": commodity,
            "ring": names.get(key) or ring,
            "res_class": res_class,
            "proof": proof,
            "count": int(signals.get(commodity) or 1),
            "hotspot_seen": commodity in signals,
            "price": prices.get(commodity),
            **(extra or {}),
        }

    # Separate event IDs do not establish distinct asteroids, so an event
    # count cannot satisfy the asteroid threshold for a measured overlap.
    # Independent notes and catalogued overlaps below remain available.
    # noté par toi : le RES et le hotspot qui le porte
    for note in notes:
        material = str(note.get("material") or "")
        level = str(note.get("res_class") or "")
        if material and level in RES_RANK:
            add(ring_key(note.get("body_name"), system_name), material, level, "note", note.get("body_name"))
    # listé : une liste communautaire nomme la marchandise et le niveau sur cet anneau
    for site in sites:
        for source in site.get("sources") or []:
            if source.get("kind") != "catalog" or not source.get("material"):
                continue
            raw = source.get("res_level")
            level = rules.res_class(raw) or (raw if raw in RES_RANK else None)
            add(
                site.get("key"),
                str(source["material"]),
                level,
                "liste",
                site.get("ring"),
                {"list_source": source.get("source")},
            )
    return sorted(
        found.values(),
        key=lambda o: (
            -(o["price"] or 0),
            -RES_RANK.get(o["res_class"], -1),
            PROOF_RANK[o["proof"]],
            -o["count"],
            o["commodity"],
        ),
    )


def _site_summary(sites: list[dict[str, Any]]) -> str | None:
    parts: list[str] = []
    for site in sites[:3]:
        klass = ring_class_text(site["class"], short=True)
        res = (
            res_text(site["res_class"])
            if terms.canonical("site", site.get("res_class"))
            else prose.text(N_("sans RES connu"))
        )
        kinds = sorted({s["kind"] for s in site["sources"]})
        origin = _joined(
            prose.text(N_(" et ")), ("drop" if k == "drop" else "note" if k == "note" else "liste" for k in kinds)
        )
        if site.get("no_res"):
            res = prose.text(N_("sans RES (ta note)"))
        parts.append(
            prose.text(
                N_("{0} ({1}, {2}, {3})"),
                _rank_native(site["ring"], ""),
                _rank_native(klass, ""),
                _rank_native(res, ""),
                _rank_native(origin, ""),
            )
        )
    return _joined(prose.text(N_(" ; ")), parts) or None


def _loop_target(
    candidate: Candidate,
    system: sqlite3.Row | None,
    settings: Settings,
    rules: GameRules,
    merit_bonus: float = 0.0,
    penalty: scoring.Factor | None = None,
    penalty_known: bool = True,
) -> power_loops.Target:
    """Le système tel que les boucles de puissance le voient : position, effet, qui le tient, bonus de l'effet, une
    station où livrer, s'il est en conflit d'acquisition, l'avantage d'escadron sur les mérites qui y vaut
    (`merit_bonus`, pour la loi neutre du marché inondé), et ses pénalités, celles du minage (`penalty`, None hors
    déstabilisation : elles pèsent aussi sur les livraisons et le marché inondé, D239)."""
    keys = set(system.keys()) if system is not None else set()
    position = None
    if system is not None and system["x"] is not None and system["y"] is not None and system["z"] is not None:
        position = (float(system["x"]), float(system["y"]), float(system["z"]))
    stations = [s for s in (candidate.evidence or {}).get("stations") or [] if isinstance(s, Mapping)]
    conflict = system["conflict_progress"] if "conflict_progress" in keys else None
    return power_loops.Target(
        place=power_loops.Place(
            int(candidate.system_address or 0), candidate.system_name, position, candidate.powerplay_state
        ),
        effect=candidate.pp_activity,
        power=candidate.controlling_power,
        bonus=float(candidate.bonus or 0.0),
        station=power_loops.has_station(stations, settings.required_pad, DAMAGED_STATION_STATES),
        in_conflict=power_loops.in_conflict(conflict, rules, settings.power),
        merit_bonus=merit_bonus,
        penalty=penalty.value if penalty is not None else 1.0,
        penalty_known=penalty_known if penalty is not None else True,
        penalty_detail=penalty.detail if penalty is not None else "",
    )


# --- minage d'acquisition : miner dans un appui, vendre dans la cible (2 octobre 2026) -------------------------------


@dataclass(frozen=True)
class AcquisitionSource:
    """Un appui d'où extraire le minerai d'une cible en acquisition : un système de ta puissance dans un des états qui
    soutiennent (`[powerplay.mining] acquisition_source_states`), à portée de la cible (`acquisition_range_ly`), avec
    ses anneaux, tes mesures et tes sessions. Le minerai de la cible elle-même ne paie rien en acquisition."""

    place: power_loops.Place
    distance_ly: float
    faction: str | None
    ring_details: list[dict[str, Any]]
    system_classes: list[str]
    sites: list[dict[str, Any]]
    prospecting: dict[str, dict[str, Any]]
    hotspots: dict[str, int]
    hotspots_by_ring: dict[str, Any]
    notes: list[dict[str, Any]]
    summary: trials.TrialSummary
    measured_rings: frozenset[str]
    fragments: float  # l'avantage sur les fragments que portaient tes sessions là-bas (`site_fragments`)
    # les autres appuis chiffrés pour la même cible (`_acquisition_choice`) : nom, état, distance, mérites/h, confiance
    others: tuple[dict[str, Any], ...] = ()
    # la vente retenue (marchandise, station) quand une station à réarmement passe devant une station mieux payée qui
    # n'en a pas : les drones s'y rachètent sans détour (2 octobre 2026)
    sale: tuple[str, str, str, str] | None = None
    # la marchandise visée quand `summary` ne garde que tes sessions qui la visaient (`_focused_summary`)
    focus: str | None = None
    # la station du plan de vente où se rachètent les drones, et son réarmement (`_rearm_sale`)
    restock: tuple[str, bool | None] | None = None
    # ses corps posables (`_bodies`), où le Rhino mine au sol quand la méthode planétaire est évaluée (4 octobre 2026)
    bodies: tuple[dict[str, Any], ...] = ()
    # Ring identities with a recorded journey from this support to a market in the target.
    trip_rings: frozenset[str] = field(default=frozenset(), kw_only=True)
    # Private provenance from the support selection, before final evaluation.
    selection_receipt: dict[str, Any] | None = None
    # In-process input identities; never included in the serialized receipt.
    selection_context: dict[str, Any] | None = field(default=None, compare=False, repr=False)

    @property
    def site_rings(self) -> list[dict[str, Any]]:
        return [site for site in self.sites if site["class"]]

    def describe(self) -> dict[str, Any]:
        """Ce que l'évaluation garde de l'appui retenu, pour la fiche et les Destinations."""
        return {
            "address": self.place.address,
            "name": self.place.name,
            "state": self.place.state,
            "distance_ly": round(self.distance_ly, 2),
            "faction": self.faction,
            "sessions": self.summary.sessions,
            "fragments": self.fragments,
            "focus": self.focus,
            "restock_station": self.restock[0] if self.restock else None,
            "others": [dict(entry) for entry in self.others],
        }

    @property
    def label(self) -> str:
        """Label the extraction system and, where applicable, the commodity targeted by the measured sessions."""
        if self.focus:
            return prose.text(
                N_("{0} (sessions de {1})"),
                _rank_native(self.place.name, ""),
                _rank_native(prose.term("commodity", self.focus), ""),
            )
        return self.place.name


def acquisition_sources(
    target: power_loops.Place, own: Iterable[power_loops.Place], rules: GameRules
) -> list[tuple[float, power_loops.Place]]:
    """Return eligible support systems by distance from an acquisition target. Use the configured support states
    and their respective ranges, requiring positions for both ends.
    """
    mining = rules.mining_rules
    if target.position is None:
        return []
    out: list[tuple[float, power_loops.Place]] = []
    for place in own:
        if place.address == target.address or place.position is None:
            continue
        if place.state not in mining.acquisition_source_states:
            continue
        reach = mining.acquisition_range_ly.get(str(place.state))
        distance = math.dist(place.position, target.position)
        if reach is not None and distance <= float(reach):
            out.append((distance, place))
    out.sort(key=lambda item: (item[0], item[1].name))
    if (validity := ranking_refresh.observing.get()) is not None:
        validity.include_origins(out, 1)
    return out


def _mined_rings(conn: sqlite3.Connection, address: int, minimum_seconds: int) -> frozenset[str]:
    """Les anneaux où tu as miné au moins `minimum_seconds` dans ce système (noms en minuscules) : un débit y est
    mesuré, et cette mesure passe devant une teneur moyenne trop faible (`_apply_ring_measurements`)."""
    rows = conn.execute(
        "SELECT body_name, SUM(duration_s) FROM mining_sessions WHERE system_address = ? AND tons > 0"
        " AND body_name IS NOT NULL GROUP BY body_name",
        (address,),
    ).fetchall()
    return frozenset(
        str(name).strip().lower() for name, seconds in rows if name and int(seconds or 0) >= minimum_seconds
    )


def _source_evidence(
    conn: sqlite3.Connection,
    distance: float,
    place: power_loops.Place,
    rules: GameRules,
    squadron: Mapping[str, str] | None,
    memo: dict[Any, Any] | None = None,
) -> AcquisitionSource:
    """Ce que l'on sait d'un appui pour y miner : ses anneaux et leurs hotspots, ses sites (drops, listes, tes
    notes), tes prospections et tes sessions là-bas. Lu une fois par table (`memo`, celui du contexte des boucles)."""
    key = ("acquisition_source", place.address)
    if memo is not None and key in memo:
        found: AcquisitionSource = memo[key]
        return replace(found, distance_ly=distance)
    name = place.name
    classes, details = _rings(conn, place.address, name)
    _level, _source, _seen, res_details = _res_evidence(conn, place.address, rules)
    notes = [dict(row) for row in repo.res_notes(conn, place.address)]
    sites = _sites(
        trials.res_drops(conn, place.address),
        [d for d in res_details if d.get("kind") == "catalog"],
        details,
        rules,
        name,
        notes,
    )
    hotspots, by_ring = _hotspots(conn, place.address, name)
    row = conn.execute("SELECT controlling_faction FROM systems WHERE system_address = ?", (place.address,)).fetchone()
    source = AcquisitionSource(
        place=place,
        distance_ly=distance,
        faction=str(row[0]) if row is not None and row[0] else None,
        ring_details=details,
        system_classes=classes,
        sites=sites,
        prospecting=_prospecting(conn, place.address, name),
        hotspots=hotspots,
        hotspots_by_ring=by_ring,
        notes=notes,
        summary=trials.summarize(conn, place.address, recent=rules.score.basket_sessions),
        measured_rings=_mined_rings(conn, place.address, rules.score.min_session_seconds),
        fragments=site_fragments(conn, place.address, squadron, rules),
        bodies=tuple(_bodies(conn, place.address, name, rules, memo)),
    )
    if memo is not None:
        memo[key] = source
    return source


def acquisition_loop(
    rate: float | None,
    capacity: int | None,
    source: AcquisitionSource,
    target: power_loops.Place,
    measures: power_loops.LoopMeasures,
    ship: str | None,
    *,
    rules: GameRules | None = None,
    sale: Mapping[str, Any] | None = None,
    discount: float = 0.0,
    commodity: str | None = None,
    method: str | None = None,
    work: trials.RhinoWork | None = None,
    role_context: ship_roles.RoleEvaluationContext | None = None,
    route_markets: tuple[tuple[int | None, str], ...] = (),
    extraction_site: str | None = None,
    precise_ground_share: bool = False,
    comparisons: _SupportComparisons | None = None,
) -> scoring.Factor | None:
    """La part d'une boucle d'acquisition passée à miner : remplir la soute à l'appui, à `rate` t/h, puis l'aller-retour
    appui ⇄ cible (`loops.mining_trip` : mesuré sur tes boucles de minage de cet appui à cette cible, sinon estimé au
    saut en charge du vaisseau de minage et à ton temps par escale).

    Avec les règles (`rules`), la soute part pleine de drones. À plus d'un drone par tonne raffinée
    (mesuré à l'appui, sinon la médiane de tes sessions), elle ne se remplit pas sans synthèse, et la boucle
    raffine ce que ses drones permettent, avec les
    synthèses que tu fais d'ordinaire ici (`mining_loops.hold_plan`) ; la phrase dit aussi combien de synthèses la
    rempliraient. `sale` : la station du plan de vente où se rachètent les drones (celle de la vente retenue, ou une
    autre escale du panier), sans détour si elle a le réarmement, sinon le détour s'ajoute. `commodity` : la
    marchandise visée, dont les boucles mesurées donnent d'abord les drones par tonne, les synthèses et le trajet.
    `discount` : la part de matériaux d'une synthèse qu'un avantage d'escadron retire. `method` : celle de l'option ;
    au sol (`planetary`), le Rhino remplit la soute sans drone (4 octobre 2026) : ni plan de drones ni rachat ; `work`,
    tes sorties du Rhino en trois temps (D217) : `rate` est alors leur débit au travail, et chaque boucle compte en plus
    leur installation et leur retour à bord. None sans débit, sans soute ou sans trajet estimable : le score dit alors
    que le temps de boucle n'est pas compté."""
    if not rate or not capacity or method in scoring.SEPARATE_ASTEROID_METHODS:
        return None
    planetary = method == "planetary"
    rearm = sale.get("rearm") if sale is not None and not planetary else None
    station = str(sale.get("station")) if sale is not None and sale.get("station") and not planetary else None
    physical = role_context is not None and role_context.physical_mining_outfit
    if physical and not role_context.fleet_ship and not planetary and rules is not None:
        physical = method in rules.tool_methods(role_context.role.field("tools").value)
    if physical:
        markets = route_markets or _route_markets((sale,) if sale is not None else ())
        site = extraction_site or (str(sale["site"]) if sale and sale.get("site") else None)
        if site and not site.casefold().startswith(source.place.name.casefold() + " "):
            site = f"{source.place.name} {site}"
        # The comparison belongs to this target and calibration. Include the exact site and stops:
        # two recorded trips between the same systems can use different rings or buyers.
        route_key = (source.place, target, id(role_context), markets, site, rearm, station, capacity)
        if comparisons is not None and route_key in comparisons.routes:
            route = comparisons.routes[route_key]
        else:
            route = power_loops.fleet_mining_trip(
                source.place,
                target,
                measures,
                role_context,
                markets=markets,
                site=site,
                rearm=rearm,
                station=station,
                capacity=capacity,
            )
            if comparisons is not None and len(comparisons.routes) < _SUPPORT_CACHE_LIMIT:
                comparisons.routes[route_key] = replace(route, text="") if route is not None else None
    elif role_context is not None and not role_context.role.legacy:
        distance = (
            math.dist(source.place.position, target.position)
            if source.place.position is not None and target.position is not None
            else None
        )
        route = power_loops._declared_route(
            source.place, distance, power_loops.Target(target, "acquisition"), measures, role_context, capacity
        )
    else:
        route = power_loops.mining_trip(
            source.place, target, measures, ship, rearm=rearm, station=station, commodity=commodity
        )
    if route is None:
        return None
    tons = float(capacity)
    hold = ""
    if comparisons is None:
        hold = (
            prose.text(N_("une soute de {0} t, au Rhino (sans drone)"), _rank_native(capacity, ""))
            if planetary
            else prose.text(N_("une soute de {0} t"), _rank_native(capacity, ""))
        )
    if rules is not None and not planetary and (role_context is None or role_context.role.legacy):
        consumption = measures.mining.laser_resources if method == "laser" else None
        consumption = consumption if consumption is not None else measures.mining
        found = consumption.drones_per_ton(source.place.address, source.place.name, commodity)
        if found is not None:
            ratio, why = found
            planned = consumption.syntheses(source.place.address, commodity)
            plan = mining_loops.hold_plan(int(capacity), ratio, planned[0] if planned else 0, rules.drones, discount)
            tons = plan.tons
            if comparisons is None:
                habit = (
                    prose.plural_text(
                        Nn_(" (ta médiane sur {0} boucle(s) ici)", " (ta médiane sur {0} boucle(s) ici)"),
                        prose.count_ref(0),
                        _rank_native(planned[1], ""),
                    )
                    if planned and planned[0]
                    else ""
                )
                hold = mining_loops.hold_text(plan, why=why, measured_syntheses=habit)
    fill = tons / float(rate) * 3600.0
    overhead = work.overhead_seconds if planetary and work is not None else 0.0
    share = fill / (fill + overhead + route.seconds)
    fraction = share if planetary and precise_ground_share else float(f"{share:.3g}")
    source_label = "toi" if route.grade != "C" else "règles"
    travel = route.seconds if planetary else None
    if comparisons is not None:
        return scoring.Factor(fraction, source_label, "", trip_seconds=travel)
    minutes = prose.legacy_decimal_replace(prose.text(N_("{0} min"), _rank_native(fill / 60.0, ".0f")), ".", ",")
    extra = ""
    if overhead:
        extra = prose.legacy_decimal_replace(
            prose.text(
                N_(" (et {0} min d'installation et de retour à bord du Rhino)"), _rank_native(overhead / 60.0, ".0f")
            ),
            ".",
            ",",
        )
    return scoring.Factor(
        fraction,
        source_label,
        prose.term_text(
            N_(
                "boucle d'acquisition : {0} du temps en minage, {1}, remplie en {2} à "
                "{3} t/h à {4}{5}, puis {6}, compté"
            ),
            N_("boucle d'{7} : {0} du temps en minage, {1}, remplie en {2} à {3} t/h à {4}{5}, puis {6}, compté"),
            _rank_native(share, ".0%"),
            _rank_native(hold, ""),
            _rank_native(minutes, ""),
            _rank_native(float(rate), ".0f"),
            _rank_native(source.place.name, ""),
            _rank_native(extra, ""),
            _rank_native(route.text, ""),
            bindings=(("effect", "acquisition"),),
        ),
        trip_seconds=travel,
    )


def rhino_trip(
    measures: mining_loops.MiningLoopMeasures, address: int | None, commodity: str | None = None
) -> scoring.Factor | None:
    """Estimate a Rhino mining round trip from boarding to docking, the sale stop and the return to the body.
    Prefer local legs for the target commodity, using the outbound duration for an unmeasured return. Fall back
    to the median of other measured Rhino loops, or None.
    """
    if address is not None:
        legs = measures.legs(address, address, commodity)
        if legs is not None:
            back = legs.back if legs.back is not None else legs.transit
            how = (
                prose.text(N_("mesurés")) if legs.back is not None else prose.text(N_("le retour compté comme l'aller"))
            )
            return scoring.Factor(
                round((legs.transit + legs.sale + back), 1),
                "toi",
                prose.plural_text(
                    Nn_(
                        "de trajet, de vente et de retour au corps ({0} sur tes {1} boucle(s) d'ici)",
                        "de trajet, de vente et de retour au corps ({0} sur tes {1} boucle(s) d'ici)",
                    ),
                    prose.count_ref(1),
                    _rank_native(how, ""),
                    _rank_native(legs.loops, ""),
                ),
            )
    found = measures.rhino_trip()
    if found is None:
        return None
    seconds, loops = found
    return scoring.Factor(
        round(seconds, 1),
        "toi",
        prose.plural_text(
            Nn_(
                "de trajet, de vente et de retour au corps (médiane de tes {0} boucle(s) au Rhino)",
                "de trajet, de vente et de retour au corps (médiane de tes {0} boucle(s) au Rhino)",
            ),
            prose.count_ref(0),
            _rank_native(loops, ""),
        ),
    )


def synthesis_discount(state: Mapping[str, str] | None, rules: GameRules) -> float:
    """La part de matériaux qu'un avantage d'escadron retire d'une synthèse de drones (« Drones basiques : -50 % »),
    dans la configuration d'aujourd'hui ; 0 sans lui. Il ne se prend qu'en principal (`faction = false`)."""
    period = current_squadron(state)
    if period is None:
        return 0.0
    advantage = rules.squadron.get(str(period.principal or ""))
    return float(advantage.discount) if advantage is not None and advantage.discount else 0.0


def _route_markets(options: Iterable[Mapping[str, Any]]) -> tuple[tuple[int | None, str], ...]:
    """Each distinct buyer in the plan adds a stop, regardless of the number of commodities."""
    return tuple(
        sorted(
            {(item.get("market_id"), str(item["station"])) for item in options if item.get("station")},
            key=lambda item: (item[1], item[0] or 0),
        )
    )


def _rearm_sale(
    usable: Sequence[dict[str, Any]],
    rate: float | None,
    capacity: int | None,
    source: AcquisitionSource,
    target: power_loops.Place,
    measures: power_loops.LoopMeasures,
    ship: str | None,
    rules: GameRules,
    discount: float,
    summary: trials.TrialSummary | None = None,
    options: list[dict[str, Any]] | None = None,
    commodity: str | None = None,
    work: trials.RhinoWork | None = None,
    role_context: ship_roles.RoleEvaluationContext | None = None,
    *,
    receipt: list[dict[str, Any]] | None = None,
    route_markets: list[tuple[int | None, str]] | None = None,
    fallback_share: float | None = None,
    unit_value: Callable[[Mapping[str, Any]], float | None] | None = None,
    confidence: str | None = None,
    historical_prices: bool = False,
    comparisons: _SupportComparisons | None = None,
) -> tuple[dict[str, Any], scoring.Factor | None, float | None, dict[str, Any]]:
    """Choose the sale and limpet restock stops and return the loop with its relative value. Keep each measured
    basket commodity at its best buyer when any planned stop offers rearm. Otherwise compare the restock detour
    with the value lost by selling at a rearming buyer. For a basket compare the complete plans, and for a
    single commodity compare merits per tonne.
    """
    top = usable[0]
    plan: dict[str, dict[str, Any]] = {}
    loop_calls: list[tuple[scoring.Factor | None, dict[str, Any]]] = []

    def finish(
        chosen: dict[str, Any], loop: scoring.Factor | None, ratio: float | None, rebuy: dict[str, Any]
    ) -> tuple[dict[str, Any], scoring.Factor | None, float | None, dict[str, Any]]:
        actual_plan = dict(plan)
        if actual_plan and str(chosen["commodity"]) in refined:
            actual_plan[str(chosen["commodity"])] = chosen
        if route_markets is not None:
            route_markets.extend(_route_markets((*actual_plan.values(), chosen, rebuy)))
        if receipt is not None:
            rebuy_proof = _basket_option_receipt(rebuy)
            matched_calls = [data for result, data in loop_calls if result is loop and data.get("sale") == rebuy_proof]
            loop_call = (
                matched_calls[0] if matched_calls and all(data == matched_calls[0] for data in matched_calls) else None
            )
            receipt.append(
                _bounded_basket_receipt(
                    {
                        "selected": _basket_option_receipt(chosen),
                        "rebuy": _basket_option_receipt(rebuy),
                        "ratio": ratio,
                        "plan": {key: _basket_option_receipt(value) for key, value in sorted(actual_plan.items())},
                        "loop_share": loop.value if loop is not None else None,
                        "loop_call": loop_call,
                    }
                )
            )
        return chosen, loop, ratio, rebuy

    def loop_for(option: Mapping[str, Any], sales: Iterable[Mapping[str, Any]]) -> scoring.Factor | None:
        result = acquisition_loop(
            rate, capacity, source, target, measures, ship, rules=rules, sale=option, discount=discount,
            commodity=commodity, method=top.get("method"), work=work,
            role_context=role_context,
            route_markets=_route_markets(sales) if role_context and role_context.physical_mining_outfit else (),
            extraction_site=top.get("site"),
            precise_ground_share=_ground(top) and not top.get("ground_rigs"), comparisons=comparisons,
        )  # fmt: skip
        if receipt is not None:
            loop_calls.append((result, {"sale": _basket_option_receipt(option), "method": top.get("method")}))
        return result

    refined = _basket_refined(summary) if summary is not None else {}
    plan = _basket_plan(summary, options or []) if summary is not None and refined else {}
    commodity_key = str(top["commodity"])
    if commodity_key in refined:
        plan[commodity_key] = top
    value = float((unit_value(top) if unit_value is not None else top.get("merits_per_ton")) or 0.0)
    whole = round(_plan_value(plan, refined), 2) if plan else 0.0
    best: tuple[dict[str, Any], scoring.Factor | None, float | None, dict[str, Any]] | None = None
    best_plan = plan
    best_rank: tuple[bool, float, float] | None = None
    for option in usable:
        if option["commodity"] != top["commodity"]:
            continue
        if option.get("site") != top.get("site") or option.get("method") != top.get("method"):
            continue
        option_plan = dict(plan)
        if commodity_key in refined:
            option_plan[commodity_key] = option
        rebuy = option
        if top.get("method") != "planetary" and option_plan:
            on_plan = next((item for item in option_plan.values() if _sale_key(item) == _sale_key(option)), None)
            rebuy = (
                on_plan
                if on_plan is not None and on_plan.get("rearm") is True
                else next((item for item in option_plan.values() if item.get("rearm") is True), None)
                or on_plan
                or next(iter(option_plan.values()))
            )
        if plan:
            selection_value = round(_plan_value(option_plan, refined), 2)
            ratio = selection_value / whole if whole > 0 else 1.0 if selection_value == 0 else None
        else:
            option_value = unit_value(option) if unit_value is not None else option.get("merits_per_ton")
            selection_value = float(option_value or 0.0)
            ratio = selection_value / value if value > 0 else 1.0 if selection_value == 0 else None
        found = loop_for(rebuy, (*option_plan.values(), option, rebuy))
        share = float(found.value) if found and found.value is not None else fallback_share
        hourly = round(
            float(rate if rate is not None else 1.0) * selection_value * (share if share is not None else 1.0), 1
        )
        route_admitted = found is not None or role_context is None or role_context.role.legacy
        grade = confidence if found is not None and found.source != "règles" else "C"
        old_price = _old_plan_price(option_plan) if historical_prices else option.get("old_quote")
        if old_price:
            grade = "C"
        rank = support_rank(
            route_admitted,
            _hourly_at_demand(hourly, option) or 0.0,
            grade,
            0.0,  # These buyers are compared for the same support and target.
            rules.score.acquisition_estimate_margin,
        )
        if best_rank is None or rank > best_rank:
            best, best_plan, best_rank = (option, found, ratio, rebuy), option_plan, rank
    if best is None:
        raise ValueError("No comparable sale for acquisition support")
    plan = best_plan
    return finish(*best)


def _focused_summary(
    conn: sqlite3.Connection,
    address: int,
    commodity: str,
    rules: GameRules,
    memo: dict[Any, Any] | None,
    vehicle: bool | None = None,
    body_name: str | None = None,
    *,
    method_history: mining_attribution.MethodHistory | None = None,
) -> trials.TrialSummary | None:
    """Use only sessions on the support site where the target commodity was the largest refined component. Return
    no local rate unless the selected sessions meet the minimum duration.
    """
    key = ("acquisition_focus", address, commodity, vehicle, body_name, "laser" if method_history is not None else None)
    if memo is not None and key in memo:
        found: trials.TrialSummary | None = memo[key]
        return found
    payments = None
    if body_name and memo is not None:
        if "body_sale_ids" not in memo:
            memo["body_sale_ids"] = trials.body_sale_ids(conn)
        payments = memo["body_sale_ids"]
    summary = trials.summarize(
        conn,
        address,
        recent=rules.score.basket_sessions,
        commodity=commodity,
        vehicle=vehicle,
        body_name=body_name,
        body_payments=payments,
        method_history=method_history,
    )
    result = summary if summary.sessions and summary.mining_seconds >= rules.score.min_session_seconds else None
    if memo is not None:
        memo[key] = result
    return result


def _family_summary(
    conn: sqlite3.Connection, address: int, ground: bool, rules: GameRules, memo: dict, body_name: str | None = None
) -> trials.TrialSummary:
    key = ("mining_family", address, ground, body_name)
    if key not in memo:
        memo[key] = trials.summarize(
            conn,
            address,
            recent=rules.score.basket_sessions,
            vehicle=ground,
            body_name=body_name,
            include_sales=not ground,
        )
    return memo[key]


def _local_summary(
    conn: sqlite3.Connection,
    address: int,
    option: Mapping[str, Any],
    summary: trials.TrialSummary,
    rules: GameRules,
    memo: dict,
    *,
    history: mining_attribution.MiningHistory | None = None,
) -> tuple[trials.TrialSummary, str, bool]:
    """Keep the hourly comparison and the winning sale on the same extraction evidence."""
    ground = _ground(option)
    method_history = None
    if option.get("method") == "laser":
        if not summary.sessions and not summary.sales:
            return summary, "system", False
        if history is None:
            if "session_method_history" not in memo:
                memo["session_method_history"] = mining_attribution.measured_history(
                    conn, repo.mining_loop_sessions(conn), rules
                )
            history = memo["session_method_history"]
        method_history = history.laser
        if address not in method_history.systems:
            return trials.TrialSummary(), "family", False
    body = option.get("body") or {}
    body_name = body.get("name") if ground else None
    if ground and (not body_name or not body.get("refined")):
        return trials.TrialSummary(), "family", False
    focused = (
        _focused_summary(
            conn, address, str(option["commodity"]), rules, memo, ground, body_name, method_history=method_history
        )
        if not ground or option.get("ground_tons")
        else None
    )
    if focused is not None:
        return focused, "commodity", True
    if ground:
        return trials.TrialSummary(), "family", False
    if method_history is not None:
        key = ("laser_family", address)
        if key not in memo:
            memo[key] = trials.summarize(
                conn, address, recent=rules.score.basket_sessions, vehicle=False, method_history=method_history
            )
        family = memo[key]
        scope = "system" if family.sessions == summary.sessions else "family"
        return family, scope, bool(family.sessions)
    if summary.vehicle_sessions:
        family = _family_summary(conn, address, False, rules, memo) if summary.sessions else summary
        return family, "family", True
    return summary, "system", True


def _ground_reference(conn, address, option, summary, rules, memo):
    if not _ground(option) or not summary.vehicle_sessions:
        return None
    body = option.get("body") or {}
    if body.get("refined") and body.get("name"):
        reference = _family_summary(conn, address, True, rules, memo, body["name"])
        if reference.mining_seconds >= rules.score.min_session_seconds and (
            reference.rhino or reference.sortie_rate_per_rig
        ):
            return reference
    return _family_summary(conn, address, True, rules, memo)


def _acquisition_options(
    conn: sqlite3.Connection,
    stations: list[sqlite3.Row],
    settings: Settings,
    rules: GameRules,
    source: AcquisitionSource,
    now: datetime,
    allowed: frozenset[str] | None,
    goals: Goals,
    name: str,
    methods: frozenset[str],
    capacity: int | None,
    learned_gain: Mapping[str, float],
    means: Mapping[str, int] | None,
    excluded: frozenset[int] = frozenset(),
    role_contexts: Mapping[str, ship_roles.RoleEvaluationContext] | None = None,
    role_metadata_cache: dict[int, _MarketRole] | None = None,
    markets: _DestinationMarkets | None = None,
) -> tuple[list[dict[str, Any]], bool, list[dict[str, Any]]]:
    """Match the target's buyers to the support system's rings, hotspots and measured yields. Include landable
    bodies when the planetary method is enabled, using the acquisition payment rule for ground minerals.
    """
    # une ceinture d'étoile seule n'est jamais un site : sans anneau de planète, l'appui ne vaut que pour son sol
    ringed = any(ring.get("kind") == "ring" for ring in source.ring_details) or any(
        site.get("ring") and not is_belt(site["ring"]) for site in source.sites
    )
    asteroid = frozenset(m for m in methods if m in ASTEROID_METHODS) if ringed else frozenset()
    planetary = "planetary" in methods and bool(source.bodies)
    if not asteroid and not planetary:
        return [], False, []
    return _market_options(
        conn,
        stations,
        settings,
        rules,
        source.site_rings,
        source.system_classes,
        now,
        allowed,
        goals,
        name,
        source.prospecting,
        source.hotspots_by_ring,
        asteroid | ({"planetary"} if planetary else set()),
        list(source.bodies) if planetary else [],
        source.ring_details,
        capacity,
        learned_gain,
        means=means,
        excluded=excluded,
        role_contexts=role_contexts,
        role_metadata_cache=role_metadata_cache,
        markets=markets,
        extraction_address=source.place.address,
        trip_rings=source.trip_rings,
        unknown_sites=any(
            site.get("ring") and not is_belt(site["ring"]) and not site.get("class") for site in source.sites
        ),
    )


def _ground(option: Mapping[str, Any]) -> bool:
    """L'option se mine-t-elle au sol, au Rhino ?"""
    return option.get("method") == "planetary"


def ground_seen(option: Mapping[str, Any]) -> bool:
    """La marchandise d'une option au sol est-elle vue sur son corps (D224) : raffinée par tes sorties du Rhino
    (`ground_tons`), ou notée à un de ses emplacements (`ground_noted`, facette « Au sol ») ? Sinon elle n'y est que
    supposée : le type du corps l'admet (`[mining.planetary]`), rien de plus."""
    return bool(option.get("ground_tons") or option.get("ground_noted") or option.get("ground_harvested"))


def _ground_seen_input(option: Mapping[str, Any] | None) -> bool | None:
    """Ce que le score reçoit (`score_candidate(ground_seen=…)`) : vue ou supposée au sol, None hors du sol."""
    return ground_seen(option) if option is not None and _ground(option) else None


def _unmeasured_ground_placement(option: Mapping[str, Any]) -> bool:
    return _ground(option) and ground_seen(option) and not option.get("ground_rigs")


def _sale_key(option: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """Identify a sale option by commodity, station, method and site. Different sites can produce the same
    commodity for the same buyer.
    """
    return (
        str(option.get("commodity") or ""),
        str(option.get("station") or ""),
        str(option.get("method") or ""),
        str(option.get("site") or ""),
    )


def _consistent_sales(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep original quotes for the sheet, but do not choose a sale with conflicting market identities."""
    markets: dict[tuple[str, str, str, str], int] = {}
    conflicts = set()
    for option in options:
        market = option.get("market_id")
        if type(market) is int and market > 0:
            key = _sale_key(option)
            if markets.setdefault(key, market) != market:
                conflicts.add(key)
    return [o for o in options if _sale_key(o) not in conflicts] if conflicts else options


def _sale_pools(
    options: list[dict[str, Any]],
    role_contexts: Mapping[str, ship_roles.RoleEvaluationContext] | None,
    settings: Settings,
    rules: GameRules,
) -> dict[bool, list[dict[str, Any]]]:
    """Use the carrying ship's pad and demand floor at every planned stop."""
    if not role_contexts:
        return {False: options, True: options}
    pools = {}
    for planetary, key in ((False, "ring_mining"), (True, "planetary_mining")):
        role = role_contexts.get(key)
        if role is None:
            pools[planetary] = []
            continue
        pad = role.role.field("pad").value
        floor = (
            _demand_floor(settings.min_demand, ship_role_reader.effective_capacity(role))
            if rules.state_prices.demand_limits_sale
            else 0
        )
        pools[planetary] = [
            o
            for o in options
            if pad in PAD_RANK
            and o.get("pad") in PAD_RANK
            and PAD_RANK[o["pad"]] >= PAD_RANK[pad]
            and (o.get("demand") or 0) >= floor
        ]
    return pools


def _coproduct_sales(rejected):
    """A measured basket can include a commodity for which there is no target hotspot."""
    return [{**option, "site": None, "usable": True} for option in rejected if option.get("coproduct_sale")]


def _extraction_sales(options: Sequence[dict[str, Any]]) -> Iterable[list[dict[str, Any]]]:
    """Group admitted quotes that share an extraction site, mineral and method."""
    groups: dict[tuple[Any, Any, Any], list[dict[str, Any]]] = {}
    for option in options:
        if option["usable"]:
            key = option.get("site"), option.get("commodity"), option.get("method")
            groups.setdefault(key, []).append(option)
    return groups.values()


def _local_sale_contenders(options: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Within one extraction plan, a better price and at least as much demand dominate."""

    def demand(option: Mapping[str, Any]) -> float:
        share = option.get("demand_share")
        return 1.0 if share is None else float(share)

    eligible: set[int] = set()
    for sales in _extraction_sales(options):
        best_share = -1.0
        for quote in sorted(sales, key=lambda o: (-o["sell_price"], -demand(o))):
            share = demand(quote)
            if share > best_share:
                eligible.add(id(quote))
                best_share = share
    return [option for option in options if id(option) in eligible]


def _final_basket_receipt(
    branch: str,
    basket: dict[str, Any] | None,
    selected: Mapping[str, Any] | None,
    options: Sequence[dict[str, Any]],
    source: AcquisitionSource | None,
    score: Mapping[str, Any],
    *,
    source_address: int | None = None,
    summary_scope: str | None = None,
    final_loop: scoring.Factor | None = None,
    final_loop_context: Mapping[str, Any] | None = None,
    ratio_proof: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind the final scored basket to the already selected support outcome."""
    if type(branch) is not str:
        return {"version": 1, "branch": "unavailable", "state": "unavailable", "reason": "valuation_branch_unknown"}
    result: dict[str, Any] = {"version": 1, "branch": branch}
    if branch == "unavailable":
        return {**result, "state": "unavailable", "reason": "valuation_unavailable"}
    if branch not in {"historical", "ratio", "single_price"}:
        return {**result, "state": "unavailable", "reason": "valuation_branch_unknown"}
    missing = False
    if branch == "historical" and (basket is None or not isinstance(basket.get("rows"), list)):
        missing = True
        basket = None
    if branch == "historical" and basket is not None:
        result.update(basket)
    result["score_merits_per_ton"] = (score.get("merits_per_ton") or {}).get("value")
    result["score_merits_per_hour"] = score.get("merits_per_hour")
    result["selected"] = _basket_option_receipt(selected) if selected is not None else None
    if (
        type(source_address) is not int
        or source_address <= 0
        or type(summary_scope) is not str
        or summary_scope not in {"commodity", "family", "system"}
    ):
        missing = True
    else:
        result["source_address"] = source_address
        result["summary_scope"] = summary_scope
    current = result["selected"]
    if not isinstance(current, dict):
        missing = True
    else:
        selected_id = current.get("market_id")
        matching_ids = {item.get("market_id") for item in options if _sale_key(item) == _sale_key(current)}
        known_ids = {item for item in matching_ids if type(item) is int and item > 0}
        if len(known_ids) > 1:
            return {**result, "state": "unlinked", "reason": "sale_identity_ambiguous"}
        if type(selected_id) is not int or selected_id <= 0:
            missing = True
        else:
            if known_ids - {selected_id}:
                return {**result, "state": "unlinked", "reason": "sale_identity_ambiguous"}
            if matching_ids != {selected_id}:
                missing = True
    if branch == "ratio":
        result["ratio_proof"] = dict(ratio_proof) if ratio_proof is not None else None
        if ratio_proof is None or any(ratio_proof.get(key) is None for key in ("value", "samples", "minimum")):
            missing = True
    final_plan = None
    plan_complete = True
    if branch == "historical" and basket is not None:
        final_plan = {}
        for row in basket["rows"]:
            if not isinstance(row, Mapping) or row.get("valued") is None:
                missing = True
                plan_complete = False
            elif row["valued"]:
                commodity, option = row.get("commodity"), row.get("option")
                if commodity is None or option is None:
                    missing = True
                    plan_complete = False
                else:
                    final_plan[commodity] = option
    for option in (final_plan or {}).values():
        if not isinstance(option, Mapping):
            missing = True
            continue
        market_id = option.get("market_id")
        if (
            isinstance(current, dict)
            and _sale_key(current) == _sale_key(option)
            and type(current.get("market_id")) is int
            and current["market_id"] > 0
            and type(market_id) is int
            and market_id > 0
            and current["market_id"] != market_id
        ):
            return {**result, "state": "unlinked", "reason": "sale_identity_ambiguous"}
        identities = {item.get("market_id") for item in options if _sale_key(item) == _sale_key(option)}
        known_ids = {item for item in identities if type(item) is int and item > 0}
        if len(known_ids) > 1:
            return {**result, "state": "unlinked", "reason": "sale_identity_ambiguous"}
        if type(market_id) is not int or market_id <= 0:
            missing = True
        else:
            if known_ids - {market_id}:
                return {**result, "state": "unlinked", "reason": "sale_identity_ambiguous"}
            if identities != {market_id}:
                missing = True
    if branch == "historical" and basket is not None and basket.get("valued_tons") == 0:
        return {**result, "state": "unavailable", "reason": "no_valued_components"}
    if source is not None:
        receipt = getattr(source, "selection_receipt", None)
        if not isinstance(receipt, dict):
            missing = True
            receipt = {}
        for before, after in (
            (receipt.get("source_address"), getattr(source.place, "address", None)),
            (getattr(source.place, "address", None), source_address),
            (receipt.get("summary_scope"), summary_scope),
        ):
            if before is None or after is None:
                missing = True
            elif before != after:
                return {**result, "state": "unlinked", "reason": "support_selection_missing"}
        outcome = receipt.get("outcome")
        if not isinstance(outcome, dict) or outcome.get("state") == "unavailable":
            missing = True
            outcome = {}

        def differs(before: Any, after: Any) -> bool:
            if isinstance(before, Mapping) and isinstance(after, Mapping):
                return any(differs(before[key], after[key]) for key in before.keys() & after.keys())
            return before is not None and after is not None and before != after

        prior = outcome.get("selected")
        if isinstance(prior, dict) and isinstance(current, dict):
            if differs(prior, current):
                return {**result, "state": "unlinked", "reason": "sale_changed"}
            if prior != current:
                missing = True
        else:
            missing = True
        prior_plan = outcome.get("plan")
        if branch == "historical":
            if final_plan is not None and isinstance(prior_plan, dict):
                if (plan_complete and set(prior_plan) != set(final_plan)) or differs(prior_plan, final_plan):
                    return {**result, "state": "unlinked", "reason": "plan_changed"}
                if prior_plan != final_plan:
                    missing = True
            else:
                missing = True
        rebuy = outcome.get("rebuy")
        loop_call = outcome.get("loop_call")
        if isinstance(loop_call, dict) and isinstance(loop_call.get("sale"), dict) and isinstance(rebuy, dict):
            if differs(loop_call["sale"], rebuy):
                return {**result, "state": "unlinked", "reason": "loop_call_unknown"}
            if loop_call["sale"] != rebuy:
                missing = True
        else:
            missing = True
        expected_restock = (
            (str(rebuy["station"]), rebuy.get("rearm"))
            if isinstance(rebuy, dict)
            and rebuy.get("station")
            and isinstance(current, dict)
            and current.get("method") != "planetary"
            and outcome.get("loop_share") is not None
            else None
        )
        restock = getattr(source, "restock", None)
        if restock is not None and expected_restock is not None:
            if len(restock) != len(expected_restock) or any(
                differs(before, after) for before, after in zip(restock, expected_restock, strict=False)
            ):
                return {**result, "state": "unlinked", "reason": "restock_changed"}
        if restock != expected_restock:
            missing = True
        prior_context = getattr(source, "selection_context", None)
        identity_keys = ("source", "target", "summary", "rules", "measures", "role")
        value_keys = ("work", "rate", "capacity", "ship", "commodity", "method", "discount")
        if not isinstance(prior_context, dict):
            prior_context = {}
            missing = True
        if not isinstance(final_loop_context, Mapping):
            final_loop_context = {}
            missing = True
        for key in (*identity_keys, *value_keys):
            if key not in prior_context or key not in final_loop_context:
                missing = True
            elif prior_context[key] is not final_loop_context[key] and prior_context[key] != final_loop_context[key]:
                if prior_context[key] is None or final_loop_context[key] is None:
                    missing = True
                else:
                    return {**result, "state": "unlinked", "reason": "loop_context_changed"}
        prior_method = prior_context.get("method")
        call_method = loop_call.get("method") if isinstance(loop_call, dict) else None
        if prior_method is None or call_method is None:
            missing = True
        elif prior_method != call_method:
            return {**result, "state": "unlinked", "reason": "loop_context_changed"}
        preliminary = outcome.get("loop_share")
        final_share = final_loop.value if final_loop is not None else None
        scored_share = score.get("loop_share")
        both_missing = preliminary is None and final_loop is None
        if both_missing and "fallback_share" in prior_context:
            fallback = prior_context["fallback_share"]
            if scored_share is None:
                missing = True
            elif (fallback if fallback is not None else 1.0) != scored_share:
                return {**result, "state": "unlinked", "reason": "loop_unlinked"}
        if not both_missing:
            known_shares = [share for share in (preliminary, final_share, scored_share) if share is not None]
            if len(known_shares) > 1 and any(share != known_shares[0] for share in known_shares[1:]):
                return {**result, "state": "unlinked", "reason": "loop_unlinked"}
            if len(known_shares) < 3:
                missing = True
        result["rearm"] = {
            "rebuy": outcome.get("rebuy")
            if isinstance(current, dict) and current.get("method") != "planetary" and not both_missing
            else None,
            "ratio": outcome.get("ratio"),
            "preliminary_loop_share": preliminary,
            "final_loop_share": final_share,
        }
    if missing:
        result.update(state="unlinked", reason="details_missing")
    elif branch != "historical":
        result["state"] = "not_historical"
    else:
        assert basket is not None
        result["state"] = "complete" if basket.get("valued_tons") == basket.get("total_tons") else "partial"
    bounded = _bounded_basket_receipt(result)
    if bounded.get("reason") == "receipt_limit":
        check = {**result, "state": "unlinked", "reason": "details_missing"}
        if not _mining_receipt_is_well_formed({"mining_basket_receipt": check}, allow_oversized=True):
            return {"version": 1, "branch": branch, "state": "unlinked", "reason": "basket_contradiction"}
        return {
            key: result.get(key) for key in ("version", "branch", "score_merits_per_ton", "score_merits_per_hour")
        } | {"state": "unlinked", "reason": "details_missing"}
    return bounded


def support_rank(
    scored: bool, hourly: float, confidence: str | None, distance: float, margin: float
) -> tuple[bool, float, float]:
    """Rank scored support systems first. An estimated option must exceed the measured option by the configured
    margin. Break otherwise equal choices by distance.
    """
    weight = 1.0 / (1.0 + margin) if confidence not in ("A", "B") else 1.0
    return (scored, hourly * weight, -distance)


_SUPPORT_CACHE_LIMIT = 2048  # Per target and outfit. A full cache falls back to normal evaluation.


@dataclass(frozen=True, slots=True)
class _SupportYield:
    """The payment and extraction facts used to compare acquisition sites."""

    rate: float | None
    rate_source: str | None
    priced: bool
    confidence: str | None
    loop_share: float | None
    work: trials.RhinoWork | None
    valuation: str


@dataclass(slots=True)
class _SupportComparisons:
    """Temporary results for one target, one ruleset and one mining calibration."""

    empty: trials.TrialSummary = field(default_factory=trials.TrialSummary)
    yields: dict[tuple[Any, ...], _SupportYield] = field(default_factory=dict)
    routes: dict[tuple[Any, ...], power_loops._Route | None] = field(default_factory=dict)


def _support_yield(price, method, summary, calibration, rules, context, inputs, basket, comparisons):
    # A measured site or basket always passes through the full evidence calculation.
    # For an empty history, site names and bonus descriptions only label the result.
    key = None
    reference = inputs["ground_reference"]
    if (
        comparisons is not None
        and basket is None
        and summary == comparisons.empty
        and (reference is None or reference == comparisons.empty)
    ):
        physical_inputs = dict(inputs)
        physical_inputs.update(
            site_name=bool(inputs["site_name"]),
            fragments_label=None,
            ground_reference=reference is not None,
            role_context=id(inputs["role_context"]),
        )
        # The caller keeps both role owners alive throughout this target's comparison.
        key = (price, method, context, tuple(physical_inputs.items()))
        if key in comparisons.yields:
            return comparisons.yields[key]
    valuation = []
    merit = scoring.score_candidate(
        price,
        method,
        summary,
        calibration,
        rules,
        context,
        **inputs,
        basket=basket,
        valuation_receipt=valuation,
        placement_rates=False,
    )
    result = _SupportYield(
        merit.tons_per_hour.value,
        merit.tons_per_hour.source,
        merit.merits_per_hour is not None,
        merit.confidence,
        merit.loop_share,
        merit.rhino,
        valuation[-1] if valuation else "unavailable",
    )
    if key is not None and len(comparisons.yields) < _SUPPORT_CACHE_LIMIT:
        comparisons.yields[key] = result
    return result


def _score_support(
    conn: sqlite3.Connection,
    candidate: Candidate,
    source: AcquisitionSource,
    top: dict[str, Any],
    usable: list[dict[str, Any]],
    options: list[dict[str, Any]],
    target: power_loops.Place,
    capacity: int | None,
    calibration: scoring.Calibration,
    rules: GameRules,
    squadron: Mapping[str, str] | None,
    context: power_loops.LoopContext,
    ship: str | None,
    effect: Any,
    distance: float,
    margin: float,
    role_context: ship_roles.RoleEvaluationContext | None = None,
    default_sale: Mapping[str, Any] | None = None,
    *,
    show_placement: bool = False,
    comparisons: _SupportComparisons | None = None,
) -> tuple[AcquisitionSource, dict[str, Any], tuple[bool, float, float]]:
    """Ce que vaut un appui pour sa vente `top` : le débit et le panier de tes sessions qui visaient cette marchandise
    (sinon de toutes tes sessions là-bas), les mérites par tonne de la loi de l'acquisition, la boucle appui ⇄ cible et
    la station où se rachètent les drones. (appui retenu pour cette vente, ligne des autres appuis, rang)."""
    place = source.place
    found = source
    # le débit et le panier de tes sessions qui visaient cette marchandise, quand il y en a ; sinon ceux de ta façon de
    # miner là-bas, au sol ou au vaisseau : une sortie du Rhino ne dit rien du débit d'un anneau, ni l'inverse
    summary_scope = "family" if _ground(top) or source.summary.vehicle_sessions else "system"
    if source.summary.sessions or _ground(top) or (source.summary.sales and top.get("method") == "laser"):
        measured, summary_scope, _ = _local_summary(
            conn,
            place.address,
            top,
            source.summary,
            rules,
            context.memo,
            history=calibration.loops.mining.extraction_history,
        )
        found = replace(
            source,
            summary=measured,
            focus=str(top["commodity"]) if summary_scope == "commodity" else None,
            fragments=_extraction_fragments(
                conn, place.address, top.get("method"), measured, source.fragments, context.memo, squadron, rules
            ),
        )
    context_score = scoring.Context(
        activity="acquisition",
        ethos=candidate.ethos,
        merit_bonus=effect.merits,
        merit_bonus_label=effect.merit_label if comparisons is None else "",
    )
    # A site summary does not identify which method produced its tons or basket.
    separate_method_rate = top.get("method") in scoring.SEPARATE_ASTEROID_METHODS
    score_inputs = dict(
        hotspot=bool(top.get("hotspot")),
        hotspot_share=top.get("hotspot_share"),
        fragments_bonus=effect.fragments,
        fragments_label=effect.label if comparisons is None else "",
        commodity=top.get("commodity"),
        ring_class=top.get("site_class"),
        presence=_plain_presence_of(top),
        site_fragments=found.fragments,
        site_name=found.label,
        capacity=capacity,
        ground_seen=_ground_seen_input(top),
        ground_rigs=top.get("ground_rigs"),
        ground_placement_unmeasured=_unmeasured_ground_placement(top),
        ground_reference=_ground_reference(conn, place.address, top, source.summary, rules, context.memo),
        role_context=role_context,
        local_rate_established=not separate_method_rate,
        loop_established=not separate_method_rate,
        basket_established=not separate_method_rate,
    )
    # A basket from other ground commodities cannot value this deposit.
    basket = (
        _basket(found.summary, options, prose.text(N_("à {0}"), _rank_native(place.name, "")))
        if not separate_method_rate and (found.focus is not None or not _ground(top))
        else None
    )
    estimate = _support_yield(
        top["sell_price"],
        top.get("method"),
        found.summary,
        calibration,
        rules,
        context_score,
        score_inputs,
        basket,
        comparisons,
    )
    confidence = estimate.confidence
    priced = estimate.priced
    if top.get("laser_hotspot_status") == "unknown" and priced:
        confidence = "C"
    branch = estimate.valuation

    def option_value(option: Mapping[str, Any]) -> float | None:
        value = scoring.option_merits_per_ton(
            option.get("sell_price"),
            calibration,
            rules,
            0.0,
            candidate.ethos * (1.0 + effect.merits),
            activity="acquisition",
            precision=2,
        )
        basket_ratio, _ = calibration.basket_reference(top.get("method"))
        if value is not None and branch == "ratio" and basket_ratio is not None:
            return round(value * basket_ratio, 2)
        return value

    ordered = [top, *(o for o in usable if o is not top)]  # la vente visée d'abord : ses stations de rachat ensuite
    selection_receipts: list[dict[str, Any]] = []
    route_markets: list[tuple[int | None, str]] = []
    chosen, loop, ratio, rebuy = _rearm_sale(
        ordered,
        estimate.rate,
        capacity,
        found,
        target,
        calibration.loops,
        ship,
        rules,
        synthesis_discount(squadron, rules),
        None if separate_method_rate or (_ground(top) and found.focus is None) else found.summary,
        options,
        str(top["commodity"]),
        work=estimate.work,
        role_context=role_context,
        receipt=selection_receipts,
        route_markets=route_markets if role_context and role_context.physical_mining_outfit else None,
        fallback_share=estimate.loop_share,
        unit_value=option_value,
        confidence=confidence,
        historical_prices=branch == "historical",
        comparisons=comparisons,
    )
    found = replace(
        found,
        # la vente retenue, quand ce n'est pas la première de l'appui : la fiche et le score la reprennent
        sale=_sale_key(chosen) if chosen is not (default_sale or usable[0]) else None,
        restock=(
            (str(rebuy.get("station") or ""), rebuy.get("rearm"))
            if rebuy.get("station") and loop is not None and not _ground(chosen) and not separate_method_rate
            else None
        ),
        selection_receipt={
            "source_address": place.address,
            "summary_scope": summary_scope,
            "outcome": selection_receipts[0],
        },
        selection_context={
            "source": found.place,
            "target": target,
            "summary": found.summary,
            "summary_scope": summary_scope,
            "valuation_branch": branch,
            "rules": rules,
            "measures": calibration.loops,
            "role": role_context,
            "work": estimate.work,
            "rate": estimate.rate,
            "fallback_share": estimate.loop_share,
            "route_markets": tuple(route_markets),
            "ground_reference": score_inputs["ground_reference"],
            "capacity": capacity,
            "ship": ship,
            "commodity": str(top["commodity"]),
            "method": (selection_receipts[0].get("loop_call") or {}).get("method"),
            "discount": synthesis_discount(squadron, rules),
        },
    )
    share = loop.value if loop is not None and loop.value is not None else estimate.loop_share
    if role_context is not None and not role_context.role.legacy and loop is None:
        priced = False
        confidence = None
    elif (loop is None or loop.source == "règles") and priced:
        confidence = "C"
    selected_basket = _basket(found.summary, options, selected=chosen) if branch == "historical" else None
    used_old_price = (
        (selected_basket is not None and selected_basket.old_quote)
        if branch == "historical"
        else chosen.get("old_quote")
    )
    if used_old_price and priced:
        confidence = "C"
    selected_value = (
        (selected_basket.value if selected_basket is not None else None)
        if branch == "historical"
        else option_value(chosen)
    )
    comparable = priced and selected_value is not None and not separate_method_rate
    hourly = (
        round(float(estimate.rate) * float(selected_value) * (share if share is not None else 1.0), 1)
        if comparable
        else 0.0
    )
    hourly = _hourly_at_demand(hourly, chosen) or 0.0
    placement = None
    if (
        selected_value is not None
        and _ground(chosen)
        and not chosen.get("ground_rigs")
        and (show_placement or ground_seen(chosen))
    ):
        selected_merit = scoring.score_candidate(
            chosen["sell_price"],
            chosen.get("method"),
            found.summary,
            calibration,
            rules,
            context_score,
            **score_inputs,
            basket=selected_basket,
            loop=loop,
            old_quote=bool(chosen.get("old_quote")),
        )
        placement = _placement_at_sale(
            selected_merit.ground_placement, chosen, route_known=comparable and loop is not None
        )
        if comparable and selected_merit.merits_per_hour is not None:
            hourly = _hourly_at_demand(selected_merit.merits_per_hour, chosen)
    rank = support_rank(comparable, hourly, confidence if comparable else None, distance, margin)
    entry = {
        "name": place.name,
        "state": place.state,
        "distance_ly": round(distance, 2),
        "merits_per_hour": round(hourly, 1) if comparable else None,
        "confidence": confidence if comparable else None,
        "commodity": chosen.get("commodity"),
        "site": chosen.get("site"),
        "station": chosen.get("station"),
        "rate_source": estimate.rate_source,
    }
    if placement is not None:
        entry["ground_placement"] = placement
    if chosen.get("laser_hotspot_status"):
        entry["laser_hotspot_status"] = chosen["laser_hotspot_status"]
    return found, entry, rank


def _acquisition_choice(
    conn: sqlite3.Connection,
    candidate: Candidate,
    target: power_loops.Place,
    stations: list[sqlite3.Row],
    settings: Settings,
    rules: GameRules,
    now: datetime,
    allowed: frozenset[str] | None,
    goals: Goals,
    methods: frozenset[str],
    capacity: int | None,
    learned_gain: Mapping[str, float],
    means: Mapping[str, int] | None,
    calibration: scoring.Calibration,
    squadron: Mapping[str, str] | None,
    context: power_loops.LoopContext,
    ship: str | None,
    role_contexts: Mapping[str, ship_roles.RoleEvaluationContext] | None = None,
    role_metadata_cache: dict[int, _MarketRole] | None = None,
    markets: _DestinationMarkets | None = None,
    *,
    sources: Sequence[tuple[float, power_loops.Place]],
) -> tuple[AcquisitionSource | None, str]:
    """L'appui où miner pour cette cible : celui dont la meilleure vente ici rapporte le plus de mérites à l'heure, par
    la même chaîne que le score (débit mesuré là-bas sur tes sessions de la marchandise visée, sinon estimé, mérites
    par tonne de la loi mesurée de l'acquisition, boucle appui ⇄ cible) ; à défaut de score, le plus proche qui a une
    vente utilisable. Un appui estimé (confiance C) ne passe devant un appui mesuré qu'en promettant
    `[score.acquisition] estimate_margin` de plus (choix d'Emerit). (None, motif) quand aucun appui à portée ou aucun
    minerai d'appui ne se vend ici."""
    if not sources:
        mining = rules.mining_rules
        reach = _joined(
            prose.text(N_(" ni ")),
            (
                prose.text(
                    N_("{0} à {1} AL"),
                    _rank_native(prose.term("pp_state", state), ""),
                    _rank_native(mining.acquisition_range_ly[state], "g"),
                )
                for state in mining.acquisition_source_states
                if state in mining.acquisition_range_ly
            ),
        )
        return None, prose.term_text(
            N_("⊘ en acquisition, le minerai doit venir d'un système d'appui : aucun {0} connu"),
            N_("⊘ en {1}, le minerai doit venir d'un système d'appui : aucun {0} connu"),
            _rank_native(reach or "appui", ""),
            bindings=(("effect", "acquisition"),),
        )
    best: tuple[tuple[bool, float, float], AcquisitionSource] | None = None
    names: list[str] = []
    scored: list[dict[str, Any]] = []
    comparisons = _SupportComparisons()
    uncertain_source = False
    margin = rules.score.acquisition_estimate_margin
    journeys = calibration.loops.mining.acquisition_routes
    ports: Iterable[int] = ()
    if journeys and "laser" in methods:
        ports = (
            markets.stations
            if markets is not None
            else _fixed_markets(stations, context.selection.excluded(target.address))
        )
    for distance, place in sources:
        source = _source_evidence(conn, distance, place, rules, squadron, context.memo)
        names.append(place.name)
        ground = "planetary" in methods and bool(source.bodies)
        ring_site = any(site.get("ring") and not is_belt(site["ring"]) for site in source.sites)
        if not ground and not any(ring.get("kind") == "ring" for ring in source.ring_details) and not ring_site:
            uncertain_source = True
            continue  # ni anneau connu, ou une ceinture d'étoile seulement (jamais un site), ni corps posable
        if ports:
            ring_keys = frozenset(
                key
                for market in ports
                for trip in journeys.get((place.address, target.address, market), ())
                if not trip.vehicle and (key := ring_key(trip.site, place.name))
            )
            if ring_keys:
                source = replace(source, trip_rings=ring_keys)
        options, _has_market, rejected = _acquisition_options(
            conn,
            stations,
            settings,
            rules,
            source,
            now,
            allowed,
            goals,
            candidate.system_name,
            methods,
            capacity,
            learned_gain,
            means,
            excluded=context.selection.excluded(target.address),
            role_contexts=role_contexts,
            role_metadata_cache=role_metadata_cache,
            markets=markets,
        )
        effect = squadron_effects(
            squadron, rules, system_faction=candidate.controlling_faction, mining_faction=source.faction
        )
        multiplier = candidate.ethos * (1.0 + effect.merits)
        coproducts = _coproduct_sales(rejected)
        for option in (*options, *coproducts):
            option["merits_per_ton"] = scoring.option_merits_per_ton(
                option.get("sell_price"), calibration, rules, 0.0, multiplier, activity="acquisition"
            )
        options, _weak = _apply_ring_measurements(
            options,
            rules.verification,
            calibration.plain_presence,
            source.measured_rings,
            _unrated(calibration, rules, source.summary),
        )
        uncertain_source = uncertain_source or any(o.get("method_unknown") and o.get("market_usable") for o in options)
        default_sale = next((o for o in options if o["usable"]), None)
        comparable_sales = _consistent_sales(options)
        usable = [o for o in comparable_sales if o["usable"]]
        if not usable:
            continue
        all_sales = _consistent_sales([*options, *coproducts]) if coproducts else comparable_sales
        sale_pools = _sale_pools(all_sales, role_contexts, settings, rules)
        choices = []
        for sales in _extraction_sales(usable):
            top = sales[0]
            selected_context = (
                role_contexts.get("planetary_mining" if _ground(top) else "ring_mining") if role_contexts else None
            )
            selected_capacity = (
                ship_role_reader.effective_capacity(selected_context) if selected_context is not None else capacity
            )
            found, entry, rank = _score_support(
                conn, candidate, source, top, sales, sale_pools[_ground(top)], target, selected_capacity,
                calibration, rules, squadron, context, ship, effect, distance, margin,
                role_context=selected_context, default_sale=default_sale, comparisons=comparisons,
            )  # fmt: skip
            choices.append((found, entry, rank, selected_context))
            if _ground(top) and ground_seen(top) and top.get("merits_per_ton") is not None:
                route = _ground_route(top, entry["merits_per_hour"], entry["confidence"], entry.get("ground_placement"))
                route.update(station=entry["station"], source_system=place.name)
                candidate.evidence.setdefault("ground_routes", []).append(route)
        # When no complete round trip is priced, prefer a plan supported by an actual basket.
        found, entry, rank, owner = max(
            choices,
            key=lambda choice: (
                choice[2],
                not choice[2][0] and (choice[0].selection_context or {}).get("valuation_branch") == "historical",
            ),
        )
        # Only the chosen sale for each support appears in the sheet.
        if owner is not None:
            entry["role_context"] = _role_metadata(owner)
        scored.append(entry)
        if best is None or rank > best[0]:
            best = (rank, found)
    if best is None:
        where = _joined(", ", names[:4])
        if uncertain_source:
            return None, prose.text(
                N_("⊘ systèmes d'appui ({0}) : site ou méthode de minage à confirmer"),
                _rank_native(where, ""),
            )
        return None, (
            prose.term_text(
                N_(
                    "⊘ en acquisition, le minerai doit venir d'un système d'appui ({0}) : "
                    "aucun de leurs anneaux connus ne donne un minerai que la cible "
                    "achète, avec les méthodes évaluées"
                ),
                N_(
                    "⊘ en {1}, le minerai doit venir d'un système d'appui ({0}) : aucun de "
                    "leurs anneaux connus ne donne un minerai que la cible achète, avec "
                    "les méthodes évaluées"
                ),
                _rank_native(where, ""),
                bindings=(("effect", "acquisition"),),
            )
        )
    # les autres appuis chiffrés, pour que la fiche dise ce qu'ils vaudraient (le mieux d'abord)
    others = [entry for entry in scored if entry["name"] != best[1].place.name]
    others.sort(key=lambda entry: -(entry["merits_per_hour"] or 0.0))
    return replace(best[1], others=tuple(others)), ""


@dataclass(frozen=True, slots=True)
class _MiningConfiguration:
    context: ship_roles.RoleEvaluationContext
    calibration: scoring.Calibration
    methods: frozenset[str]
    commodities: frozenset[str]
    description: dict[str, Any]


def _mining_configurations(conn, rules, snapshot, power, allowed):
    contexts = _comparison_contexts(snapshot)
    if not contexts:
        return ()
    shared = scoring.calibrate(conn, rules, power=power, include_market_facts=False)
    calibrated = scoring.fleet_calibrations(conn, rules, contexts, power=power, base=shared)
    configurations = []
    for context in contexts:
        methods = _context_methods(context, rules)
        if allowed is not None:
            methods &= allowed
        commodities = frozenset(rules.entries(methods))
        if "planetary" in methods:
            commodities |= rules.planetary.keys()
        calibration = calibrated[context.fingerprint]
        description = {
            **_ship_description(context, snapshot.ship_labels),
            "methods": sorted(methods),
            "throughput_basis": calibration.mining_rate_basis,
            "throughput_donors": calibration.mining_rate_models,
        }
        configurations.append(
            _MiningConfiguration(
                context,
                calibration,
                methods,
                commodities,
                description,
            )
        )
    return tuple(configurations)


def _ship_description(context, labels=()):
    role = context.role
    ship = context.fleet_ship
    name, ident = next(((name, ident) for key, name, ident in labels if key == role.role), (None, None))
    result = {
        "fingerprint": context.fingerprint,
        "assignment": context.assignment,
        "ship_key": role.ship_key,
        "model": role.field("model").value,
        "name": ship.name if ship else name,
        "ident": ship.ident if ship else ident,
        "equipment": ship.equipment if ship else role.mode,
        "at": role.reference.timestamp if role.reference else ship.at if ship else None,
        "pad": role.field("pad").value,
        "capacity": ship_role_reader.effective_capacity(context),
        "capacity_source": role.field(context.capacity_field()).source,
        "vehicle": role.field("vehicle").value if context.assignment == "planetary_mining" else None,
        "tools": role.field("tools").value,
        "tool_counts": ship.tool_counts if ship else (),
        "equipment_source": ship.source if ship else None,
    }
    if context.assignment in ship_roles.CARGO_ASSIGNMENTS and any(
        role.field(key).origin == "user" for key in ("capacity", "pad")
    ):
        result["equipment"] = "custom"
        if role.mode == "automatic" and role.ship_key is None:
            result.update(model=None, name=None, ident=None)
    for key in ("name", "ident"):
        result[key] = str(result[key]).strip() or None if result[key] is not None else None
    result["sort"] = _ship_sort_value(result)
    return result


def _ship_sort_value(item):
    if not item:
        return None
    return (item.get("name") or ship_name(item.get("model")) or item.get("model") or "").casefold() or None


@dataclass(frozen=True, slots=True)
class _CargoOutfit:
    loop: power_loops.LoopContext
    ship: dict[str, Any]


def _cargo_configurations(snapshot, base, role_loops):
    """Pair only assignments that can actually be flown together, once for the whole table."""
    assignments = ("power_transport", "flood")
    compared = set(snapshot.fleet_assignments).intersection(assignments)
    if not compared and not any(
        context.physical_cargo_outfit for context in snapshot.contexts if context.assignment in assignments
    ):
        return None
    by_assignment = {}
    for key in assignments:
        if key in compared:
            contexts = snapshot.fleet_for(key)
            loops = [base.for_role(ctx) for ctx in contexts]
        else:
            loops = [(role_loops or {}).get(key, base)]
        by_assignment[key] = [
            _CargoOutfit(loop, _ship_description(loop.role_context, snapshot.ship_labels) if loop.role_context else {})
            for loop in loops
        ]
    floods = list(by_assignment["flood"])
    pairs = []
    for transport in by_assignment["power_transport"]:
        index = next((i for i, outfit in enumerate(floods) if transport.loop.same_configuration(outfit.loop)), None)
        pairs.append((transport, floods.pop(index) if index is not None else None))
    pairs.extend((None, outfit) for outfit in floods)
    return tuple(pairs)


def _cargo_comparison(configurations, candidate, target, stations, rules, calibration):
    """Select each activity's best actual rotation and retain its competitors for the sheet."""
    station_facts = [dict(station) for station in stations]
    targets = {}
    best = {}
    options = []
    for transport, flood in configurations:
        outfit = transport or flood
        pad = outfit.loop.required_pad
        if pad not in targets:
            targets[pad] = replace(
                target, station=pad in PAD_RANK and power_loops.has_station(station_facts, pad, DAMAGED_STATION_STATES)
            )
        destination = targets[pad]
        lines = power_loops.loop_lines(
            destination,
            outfit.loop,
            rules,
            calibration,
            flood_context=flood.loop if flood else None,
            transport_enabled=transport is not None,
            flood_enabled=flood is not None,
        )
        estimates = {}
        for line in lines:
            owner = flood if line.key == power_loops.FLOOD else transport
            rate = line.merits_per_hour
            plan = line.plan or {}
            priority = (
                rate is None,
                -(rate or 0),
                {"A": 0, "B": 1, "C": 2}.get(line.confidence, 3),
                plan.get("origin_pad_status") == "unknown" or "buy_stock" in plan and plan["buy_stock"] is None,
                plan.get("duration_seconds") or math.inf,
                plan.get("purchase_cost", 0),
                owner.ship.get("fingerprint") or "",
            )
            estimate = {"merits_per_hour": rate, "confidence": line.confidence}
            if rate is None:
                estimate["reason"] = line.blocked or line.unavailable or "rate_unavailable"
            elif plan:
                estimate["plan"] = plan
            estimates[line.key] = estimate
            if line.key not in best or priority < best[line.key][0]:
                best[line.key] = (priority, line, owner, estimate)
        if not destination.station:
            for key, active in ((power_loops.TRANSPORT, transport), (power_loops.FLOOD, flood)):
                if active and (rule := rules.activities.get(key)) and rule.pays(target.effect, target.power):
                    estimates.setdefault(key, {"reason": "no_accessible_station" if pad in PAD_RANK else "pad_unknown"})
        if estimates and outfit.ship:
            options.append(
                {
                    **{
                        key: outfit.ship[key]
                        for key in ("model", "name", "ident", "ship_key", "pad", "capacity", "equipment", "at")
                    },
                    "activities": estimates,
                }
            )
    if options and candidate.status != "exclu":
        candidate.evidence["cargo_ship_options"] = options
    lines = [line for _, line, _, _ in best.values()]
    winners = {key: (owner, estimate) for key, (_, _, owner, estimate) in best.items()}
    return lines, winners


def _fleet_skip(configuration, stations, markets, allowed):
    context = configuration.context
    if context.role.reasons:
        return context.role.reasons[0]
    if not configuration.methods:
        return "method_unavailable"
    pad = ship_role_reader.effective_pad(context)
    if pad not in PAD_RANK:
        return "pad_unknown"
    hold = ship_role_reader.effective_capacity(context)
    if hold is None or hold <= 0:
        return "useful_capacity_unknown" if hold is None else "useful_capacity_zero"
    ports = {key for key, station in stations.items() if PAD_RANK.get(station["max_pad"], 0) >= PAD_RANK[pad]}
    if not ports:
        return "no_accessible_station"
    commodities = configuration.commodities if allowed is None else configuration.commodities & allowed
    if not markets.has_buyer(ports, commodities):
        return "no_sale"
    return None


def evaluate_system(
    conn: sqlite3.Connection,
    address: int,
    fallback_name: str | None,
    settings: Settings,
    rules: GameRules,
    now: datetime,
    reference: tuple[float, float, float] | None,
    allowed: frozenset[str] | None = None,
    goals: Goals | None = None,
    methods: frozenset[str] | None = None,
    calibration: scoring.Calibration | None = None,
    territory: Territory | None = None,
    penalties: Mapping[int, Any] | None = None,
    penalty_readings: PenaltyReadings | None = None,
    focus: Mapping[tuple[int, str], bool] | None = None,
    carriers: Mapping[str, list[tuple[float, float, float]]] | None = None,
    means: Mapping[str, int] | None = None,
    squadron: Mapping[str, str] | None = None,
    activities: frozenset[str] | None = None,
    followed_faction: str | None = None,
    loop_context: power_loops.LoopContext | None = None,
    fleet: repo.Fleet | None = None,
    selection: market_selection.Snapshot | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    role_loops: Mapping[str, power_loops.LoopContext] | None = None,
    fleet_configurations: tuple[_MiningConfiguration, ...] | None = None,
    cargo_configurations=None,
    role_fingerprint: str | None = None,
    activity_target_rules: dict[str, tuple[applied_rules.ActivityTargetRule, ...]] | None = None,
    mining_candidate: bool = True,
) -> Candidate:
    """Évalue un système. `followed_faction` : la faction suivie (écran Stratégie, sinon celle de l'escadron), dont la
    règle de juridiction écarte ici les activités qui la toucheraient (décision 6). `loop_context` : tes systèmes, leurs
    marchés et ta soute pour les boucles de puissance, lus une fois par table (lus ici à défaut). `fleet` : tes
    vaisseaux (`repo.fleet` : courant, de minage, de transport), lus une fois par table (lus ici à défaut)."""
    activities = activities if activities is not None else DEFAULT_ACTIVITIES
    role_snapshot = (
        role_snapshot
        if role_snapshot is not None
        else ship_role_reader.load(conn, settings, rules, now, methods=methods)
    )
    role_contexts = _calculation_contexts(role_snapshot)
    role_metadata_cache: dict[int, _MarketRole] = {}
    if not mining_candidate:
        fleet_configurations = ()
    elif fleet_configurations is None:
        fleet_configurations = _mining_configurations(conn, rules, role_snapshot, settings.power, methods)
    fleet_roles = tuple(plan.context for plan in fleet_configurations)
    role_pads = _calculation_pads(
        role_contexts, (*fleet_roles, *role_snapshot.fleet_cargo), role_snapshot.fleet_assignments
    )
    if selection is None:
        selection = loop_context.selection if loop_context is not None else market_selection.load(conn)
    elif loop_context is not None and selection.stamp != loop_context.selection.stamp:
        raise ValueError("market selection and loop context must share one snapshot")
    system = conn.execute("SELECT * FROM systems WHERE system_address = ?", (address,)).fetchone()
    name = (system["name"] if system is not None and system["name"] else fallback_name) or str(address)
    candidate = (
        _RankedCandidate(system_address=address, system_name=name)
        if prose.is_structured()
        else Candidate(system_address=address, system_name=name)
    )
    if type(candidate) is _RankedCandidate:
        candidate._rank_terms_code = terms.current()
    methods = (
        ranking_mining_methods(role_snapshot, role_contexts, rules, methods, settings.mining_methods, fleet_roles)
        if mining_candidate
        else frozenset()
    )
    if role_contexts or role_snapshot.fleet_assignments:
        # This union admits the system. Each ship still checks every stop against its own pad.
        settings = replace(settings, required_pad=min(role_pads, key=PAD_RANK.__getitem__) if role_pads else "S")
    candidate.mining_methods = [m for m in METHODS if m in methods]
    # ciblage relevé par toi pour aujourd'hui (le jour du jeu, `FocusRules.day`) : lu quel que soit l'état du système,
    # le bonus « Focused Undermining » ne s'ajoutant qu'en Undermining. Sans relevé, le système est traité comme non
    # ciblé : ta puissance n'en cible que trois par jour, et une cible d'hier ne l'est plus forcément aujourd'hui.
    today = rules.focus.day(now)
    if focus is not None:
        candidate.focused = bool(focus.get((address, today), False))
    else:
        row = repo.system_focus(conn, address, today)
        if row is not None:
            candidate.focused = bool(
                row["focused"] and repo.focus_owner(conn, row, rules.focus) in (None, canonical_power(settings.power))
            )
    if goals is None:
        goals = active_goals(conn, now)
    if system is not None:
        candidate.controlling_power = system["controlling_power"]
        candidate.powerplay_state = system["powerplay_state"]
        candidate.pp_observed_at = system["pp_observed_at"]
        candidate.population = system["population"] if "population" in system.keys() else None
        if "faction_state" in system.keys():
            candidate.controlling_faction = system["controlling_faction"]
            candidate.faction_state = system["faction_state"]
            candidate.economy = system["economy"]
            try:
                states = json.loads(system["faction_states"] or "[]")
            except ValueError:
                states = []
            candidate.faction_states = [str(s) for s in states] if isinstance(states, list) else []
        if "security" in system.keys():
            candidate.security = system["security"]
            try:
                pending = json.loads(system["faction_pending_states"] or "[]")
            except ValueError:
                pending = []
            candidate.faction_pending_states = [str(s) for s in pending] if isinstance(pending, list) else []
        # An unoccupied system is an acquisition target only if the player’s power is present.
        known = system.keys()
        candidate.pp_activity = activity_for(
            candidate.controlling_power,
            candidate.powerplay_state,
            settings.power,
            rules.hostile_states,
            stored_powers(
                system["powers"] if "powers" in known else None,
                system["conflict_progress"] if "conflict_progress" in known else None,
            ),
        )
        if candidate.pp_activity == "undermining":
            candidate.bonus = rules.bonus(settings.power, candidate.pp_activity)
            if candidate.focused:
                candidate.bonus += rules.bonus(settings.power, "focused_undermining")
            # la puissance visée est-elle vulnérable à la vente de minerai ? (Zemina Torval : ×1,5)
            candidate.vulnerability = rules.vulnerability(candidate.controlling_power)
        elif candidate.pp_activity == "reinforcement":
            # renforcement de ta propre puissance : son bonus (négatif) et l'éthos minier de ta puissance, dans
            # son propre champ ; la vulnérabilité reste à 1, elle ne vaut que contre la puissance visée
            candidate.bonus = rules.bonus(settings.power, "reinforcement")
            candidate.ethos = rules.ethos(settings.power, "reinforcement")
        candidate.penalties_apply = rules.penalties_apply(candidate.pp_activity)
        if system["x"] is not None:
            if territory is None:
                territory = repo.power_territory(conn, settings.power)
            front = nearest_own_system(
                territory,
                (float(system["x"]), float(system["y"]), float(system["z"])),
                rules.frontline_states,
            )
            if front is not None:
                candidate.frontline_distance_ly, candidate.frontline_system, candidate.frontline_state = front
        if reference is not None and system["x"] is not None:
            candidate.distance_ly = round(
                math.dist(reference, (float(system["x"]), float(system["y"]), float(system["z"]))), 1
            )
    penalty_row = penalties.get(address) if penalties is not None else repo.system_penalties(conn, address)
    if penalty_row is not None:
        # Strength penalties can change at promotion. Keep the old pair for dated sales in its own state.
        then = repo.reading_state(conn, address, str(penalty_row["observed_at"]))
        if candidate.penalties_apply and then and candidate.powerplay_state and then != candidate.powerplay_state:
            candidate.stale_penalties = {
                "ssp": penalty_row["ssp"],
                "bfp": penalty_row["bfp"],
                "state": then,
                "observed_at": penalty_row["observed_at"],
            }
        else:
            # un relevé est gardé même hors sape (système qui a changé de main) : il reste lisible et effaçable
            candidate.ssp, candidate.bfp = penalty_row["ssp"], penalty_row["bfp"]
            candidate.penalties_observed_at = penalty_row["observed_at"]
    # SSP et BFP ne pèsent qu'en sape : ailleurs, rien n'est deviné (décision 4)
    if candidate.penalties_apply and (not candidate.ssp or not candidate.bfp):
        if penalty_readings is None:
            if territory is None:
                territory = repo.power_territory(conn, settings.power)
            penalty_readings = _penalty_readings(conn, penalties, territory, rules)
        ssp_readings, bfp_readings = penalty_readings
        if not candidate.ssp:
            guess = _estimate_ssp(candidate.powerplay_state, candidate.population, ssp_readings)
            if guess is not None:
                candidate.ssp_estimated, candidate.penalty_readings = guess
        if not candidate.bfp:
            guess = _estimate_penalty(candidate.frontline_distance_ly, bfp_readings)
            if guess is not None:
                candidate.bfp_estimated = guess[0]
                candidate.penalty_readings = max(candidate.penalty_readings, guess[1])

    # preuves de site : signaux, listes, drops
    res_level, res_source, res_seen_at, res_details = _res_evidence(conn, address, rules)
    drop = trials.res_verification(conn, address, rules, now)
    if drop is not None:
        if drop["valid"] and (validity := ranking_refresh.observing.get()) is not None:
            elapsed = (now - parse_timestamp(drop["at"])).total_seconds()
            validity.limit(rules.verification.res_drop_valid_days * 86400 - elapsed)
        res_details.append({"kind": "drop", **drop})
        if drop["valid"] and RES_RANK.get(drop["res_class"], -1) >= RES_RANK.get(res_level or "", -1):
            res_level, res_source, res_seen_at = drop["res_class"], "drop", drop["at"]
    notes = [dict(row) for row in repo.res_notes(conn, address)]
    for note in notes:  # RES vu dans la carte du système, noté par toi : aussi sûr qu'un drop
        res_details.append(
            {
                "kind": "note",
                "ring": note.get("body_name"),
                "res_class": note.get("res_class"),
                "at": note.get("noted_at"),
            }
        )
        level = str(note.get("res_class") or "")
        if level in RES_RANK and RES_RANK[level] >= RES_RANK.get(res_level or "", -1):
            res_level, res_source, res_seen_at = level, "note", note.get("noted_at")
    candidate.res_level, candidate.res_source, candidate.res_seen_at = res_level, res_source, res_seen_at
    system_classes, ring_details = _rings(conn, address, name) if mining_candidate else ([], [])
    drops = trials.res_drops(conn, address)
    sites = _sites(drops, [d for d in res_details if d.get("kind") == "catalog"], ring_details, rules, name, notes)
    site_rings = [s for s in sites if s["class"]]
    site_classes = sorted({s["class"] for s in site_rings})
    candidate.ring_classes = site_classes or system_classes
    candidate.site_summary = _site_summary(sites)
    prospecting = _prospecting(conn, address, name) if mining_candidate else {}
    candidate.prospect_summary = _prospect_summary(sites, prospecting, methods)
    stations = _stations(conn, address)
    candidate.orbital_port = any(is_orbital_port(s["station_type"]) and not s["is_carrier"] for s in stations)
    candidate.megaship = any(is_megaship(s["station_type"]) for s in stations)
    bodies = (
        _bodies(conn, address, name, rules, loop_context.memo if loop_context is not None else None)
        if mining_candidate
        else []
    )
    candidate.landable_bodies = len(bodies)
    candidate.planetary_summary = _planetary_summary(bodies) if "planetary" in methods else None
    shown_bodies = bodies[:3] if "planetary" in methods else []  # ceux que nomme le résumé planétaire
    candidate.site_names = [str(site["ring"]) for site in sites[:3] if site.get("ring")]
    candidate.site_names += [str(body["short"]) for body in shown_bodies]
    candidate.body_classes = sorted(
        {key for body in shown_bodies if (key := terms.canonical("body_class", body.get("class")))}
    )

    # carrier forteresse : connu, ou absence vérifiée par tes passages
    candidate.carrier_status, carrier_details = _carrier_status(conn, address, stations)
    evidence = trials.carrier_verification(conn, address, rules, now) if candidate.carrier_status == "inconnu" else None
    if evidence and evidence["valid"] and (validity := ranking_refresh.observing.get()) is not None:
        # The absence is valid through the last allowed cycle, including every day before that tick.
        try:
            expires = cycle_start(evidence["cycle_id"] + rules.verification.carrier_absence_valid_cycles)
        except OverflowError:
            pass  # A cycle beyond the representable dates cannot expire during a later evaluation.
        else:
            validity.limit((expires - now).total_seconds())
    carrier_check = None
    # la question ne se pose que dans un Stronghold hostile : ailleurs la vérification ne prouve rien (un carrier ne
    # tient que dans un Stronghold, le tien ne gêne pas ton renforcement), et l'évaluation dit plus bas « sans objet »
    # au lieu d'afficher un « carrier forteresse absent » que la règle rend vain (relecture de l'écran Ici, 28/09/2026)
    if candidate.carrier_status == "inconnu" and not _carrier_moot(candidate, rules):
        carrier_check = evidence
        if carrier_check is not None:
            carrier_details = {**carrier_details, "verification": carrier_check}
            if carrier_check["valid"]:
                candidate.carrier_status = "absent"
                candidate.add_check(
                    prose.text(
                        N_("{0} absent : honk le {1}, {2} min sur place, cycle {3}"),
                        _rank_native(carrier_word(), ""),
                        _rank_native(fmt_day(carrier_check["verified_at"]), ""),
                        _rank_native(carrier_check["dwell_s"] // 60, ""),
                        _rank_native(carrier_check["cycle_id"], ""),
                    ),
                    label=prose.text(N_("{0} absent"), _rank_native(carrier_word(), "")),
                    detail=prose.text(
                        N_("honk le {0}, {1} min sur place, cycle {2}"),
                        _rank_native(fmt_day(carrier_check["verified_at"]), ""),
                        _rank_native(carrier_check["dwell_s"] // 60, ""),
                        _rank_native(carrier_check["cycle_id"], ""),
                    ),
                    verified=True,
                )
    elif candidate.carrier_status == "inconnu":
        # Keep the discovery scan visible on the sheet even when it contributes no verification points.
        if evidence is not None and evidence["valid"]:
            carrier_details = {**carrier_details, "verification": evidence}

    # tes essais
    summary = (
        trials.summarize(conn, address, recent=rules.score.basket_sessions)
        if mining_candidate
        else trials.TrialSummary()
    )
    candidate.trials = summary.sessions
    candidate.tons_per_hour = summary.tons_per_hour
    candidate.merits_per_ton = summary.merits_per_ton
    candidate.merits_per_hour = summary.merits_per_hour
    if summary.merits_per_ton is not None and summary.best_sale is not None:
        best_sale = summary.best_sale
        candidate.add_check(
            prose.plural_text(
                Nn_("{0} mérites/t vendus ici ({1} à {2}, le {3})", "{0} mérites/t vendus ici ({1} à {2}, le {3})"),
                prose.count_ref(0),
                _rank_native(summary.merits_per_ton, ".1f"),
                _rank_native(prose.term("commodity", best_sale["commodity"]), ""),
                _rank_native(best_sale["station_name"] or prose.text(N_("station inconnue")), ""),
                _rank_native(fmt_day(best_sale["sold_at"]), ""),
            ),
            label=prose.plural_text(
                Nn_("{0} mérites/t vendus ici", "{0} mérites/t vendus ici"),
                prose.count_ref(0),
                _rank_native(summary.merits_per_ton, ".1f"),
            ),
            detail=prose.text(
                N_("{0} à {1}, le {2}"),
                _rank_native(prose.term("commodity", best_sale["commodity"]), ""),
                _rank_native(best_sale["station_name"] or prose.text(N_("station inconnue")), ""),
                _rank_native(fmt_day(best_sale["sold_at"]), ""),
            ),
            verified=True,
        )
    candidate.verification = {"carrier": carrier_check, "res_drop": drop, "trials": summary.as_dict()}
    hotspots, hotspots_by_ring = _hotspots(conn, address, name) if mining_candidate else ({}, {})
    candidate.evidence = {
        "quote_age_limits": {"fresh_hours": settings.market_fresh_hours, "old_hours": settings.market_max_age_hours},
        "market_selection": selection.facts(conn, address),
        "res": res_details,
        "system_res_level": _system_hunting_ground(res_level, res_details, sites, name, rules),
        "rings": ring_details,
        "system_ring_classes": system_classes,
        "sites": sites,
        "hotspots": hotspots,
        "hotspots_by_ring": hotspots_by_ring,
        "hotspot_survey_complete": _complete_hotspot_surveys(ring_details, hotspots_by_ring),
        "carrier": carrier_details,
        "stations": [dict(s) for s in stations],
        "bodies": bodies[:12],
    }
    if (
        candidate.pp_activity in ("undermining", "reinforcement")
        and methods == {"laser"}
        and _survey_excludes_targets(allowed, ring_details, sites, hotspots_by_ring, rules)
    ):
        candidate.evidence["laser_hotspot_absent"] = True
    if not candidate.system_res_level and (beacon := _navigation_beacon(conn, address)):
        candidate.evidence["navigation_beacon"] = beacon
    if candidate.powerplay_state == "Unoccupied" and system is not None:
        known = system.keys()
        candidate.evidence["rare_acquisition_power_present"] = rare_eligibility.acquisition_presence(
            candidate.powerplay_state,
            settings.power,
            system["powers"] if "powers" in known else None,
            system["conflict_progress"] if "conflict_progress" in known else None,
        )
    if role_contexts or role_snapshot.fleet_assignments:
        candidate.evidence["role_fingerprint"] = role_fingerprint or ranking_role_fingerprint(role_snapshot)
        candidate.evidence["role_contexts"] = {
            key: _role_metadata(context)
            for key, context in role_contexts.items()
            if key not in ship_roles.CARGO_ASSIGNMENTS or key not in role_snapshot.fleet_assignments
        }

    # éligibilité Powerplay
    if candidate.powerplay_state is None:
        candidate.add_reason(prose.text(N_("état Powerplay inconnu : lancer `emerit powerplay-refresh`")))
        candidate.add_check(prose.text(N_("état Powerplay")), kind="powerplay", automatic=True)
    elif mining_candidate and candidate.controlling_power == settings.power:
        # miner chez soi rapporte des mérites de renforcement : le minerai doit être extrait ET vendu
        # dans le même système (règle du jeu), et le bonus de renforcement du fichier de règles
        # (-35 %) s'applique à la place de celui de sape. Jamais mesuré chez toi : confiance C.
        candidate.add_reason(
            prose.text(
                N_(
                    "système de ta puissance : {0}, minerai extrait et vendu ici ({1} de "
                    "mérites, valeur du fichier de règles)"
                ),
                _rank_native(effect_text("reinforcement"), ""),
                _rank_native(rules.bonus(settings.power, "reinforcement"), "+.0%"),
            )
        )
        candidate.add_check(
            prose.term_text(
                N_("mérites du renforcement jamais mesurés : relever ceux de ta première vente de minerai ici"),
                N_("mérites du {0} jamais mesurés : relever ceux de ta première vente de minerai ici"),
                bindings=(("effect", "reinforcement"),),
            ),
            label=prose.term_text(
                N_("mérites du renforcement jamais mesurés"),
                N_("mérites du {0} jamais mesurés"),
                bindings=(("effect", "reinforcement"),),
            ),
            detail=prose.text(N_("relever ceux de ta première vente de minerai ici")),
            mining=True,
        )
    elif candidate.pp_activity == "acquisition":
        # un système inoccupé n'est plus écarté d'office : les activités qui y paient se chiffrent, le minage depuis un
        # appui de ta puissance compris (le minerai s'y vend mais s'extrait ailleurs, 02/10/2026)
        if mining_candidate:
            candidate.add_reason(acquisition_text(rules))
    elif candidate.powerplay_state == "Unoccupied":
        # inoccupé, mais ta puissance n'est pas de celles qui peuvent l'acquérir (`Powers` du système, D195) : l'état
        # dans les termes figés du classement (`terms.using`)
        _exclude(
            candidate,
            prose.text(
                N_("{0} hors de portée de ta puissance : elle n'est pas de celles qui peuvent l'acquérir"),
                _rank_native(terms.inline("pp_state", "Unoccupied"), ""),
            ),
        )
    elif candidate.pp_activity != "reinforcement" and candidate.powerplay_state not in rules.hostile_states:
        _exclude(
            candidate,
            prose.text(
                N_("état {0} : sans effet Powerplay connu pour ta puissance"),
                _rank_native(candidate.powerplay_state, ""),
            ),
        )
    hq_power = rules.hq_power(name)
    if hq_power is not None:
        _exclude(candidate, prose.text(N_("capitale de {0} : écartée par règle"), _rank_native(hq_power, "")))
    if (
        candidate.carrier_status == "présent"
        and rules.carrier_only_in_stronghold
        and candidate.powerplay_state not in (None, "Stronghold")
    ):
        # A carrier observation becomes stale if the system stops being a Stronghold at the weekly tick.
        candidate.carrier_status = "sans objet"
        candidate.add_reason(
            prose.text(
                N_("{0} vu quand le système était {1} : périmé"),
                _rank_native(carrier_word(), ""),
                _rank_native(prose.term("pp_state", "Stronghold"), ""),
            )
        )
    if candidate.carrier_status == "présent" and rules.exclude_stronghold_carrier:
        if candidate.pp_activity == "undermining":
            # celui de la puissance qui tient le système : il annule la sape activité par activité, le catalogue
            # dit lesquelles y résistent (`stronghold_carrier = "works"`), et le système reste une destination
            candidate.evidence["carrier_blocks"] = True
            candidate.add_reason(carrier_text(rules, candidate.controlling_power))
        elif candidate.pp_activity == "reinforcement":
            candidate.add_reason(
                prose.term_text(
                    N_("{0} de ta puissance : il n'annule que la déstabilisation de ses ennemis, pas ton renforcement"),
                    N_("{0} de ta puissance : il n'annule que la {1} de ses ennemis, pas ton {2}"),
                    _rank_native(carrier_word(), ""),
                    bindings=(("effect", "undermining"), ("effect", "reinforcement")),
                )
            )

    # station et marché ; les points à vérifier qui suivent sont ceux du minage
    if followed_faction:
        candidate.evidence["jurisdiction"] = {
            "faction": followed_faction,
            "system": same_faction(candidate.controlling_faction, followed_faction),
            "port": ports_followed(stations, followed_faction),
        }
    if not mining_candidate:
        # A non-mining row may still compare cargo ships, and bounty and cargo
        # estimates use the same squadron effects and penalties as a full sheet.
        candidate.evidence["activities_without_mining"] = True
        if calibration is None:
            calibration = scoring.calibrate(conn, rules, power=settings.power, include_market_facts=False)
        effect = squadron_effects(squadron, rules, system_faction=candidate.controlling_faction)
        context = _score_context(candidate, calibration, effect)
        base = _set_system_factors(candidate, calibration, rules, settings, context)
        return _finish_activities(
            candidate,
            system,
            stations,
            settings,
            rules,
            activities,
            calibration,
            context,
            effect,
            base,
            carriers,
            carrier_check,
            loop_context,
            role_loops,
            role_contexts,
            cargo_configurations,
            role_snapshot.ship_labels,
            activity_target_rules,
        )
    candidate.evidence["prospecting"] = prospecting
    # la soute de minage : ton réglage, sinon ton dernier vaisseau équipé pour le minage, sinon le vaisseau courant ;
    # elle ne pèse sur une option que si la demande borne la vente (`[market] demand_limits_sale`, faux depuis la mesure
    # du 27/09/2026) ; la soute du vaisseau courant reste celle de ce que tu transportes (STOP, place libre)
    ships = (
        fleet
        if fleet is not None
        else role_snapshot.legacy_ships
        if role_snapshot.legacy_ships is not None
        else repo.Fleet()
        if role_contexts
        else repo.fleet(conn)
    )
    if fleet_roles:
        capacity, capacity_source = None, "role"
    elif ring_context := role_contexts.get("ring_mining"):
        capacity, capacity_source = ship_role_reader.effective_capacity(ring_context), "role"
    else:
        capacity, capacity_source = repo.mining_capacity(conn, ships)
    candidate.evidence["cargo_capacity"] = repo.cargo_capacity(conn)
    candidate.evidence["mining_capacity"] = capacity
    candidate.evidence["capacity_source"] = capacity_source
    candidate.evidence["ship"] = repo.get_meta(conn, repo.SHIP_META_KEY)
    if ships.mining is not None:
        # ton dernier vaisseau de minage, à côté du réglage : la fiche dit l'écart sans remplacer ton choix (D195)
        candidate.evidence["mining_ship"] = {
            "name": ships.mining.name,
            "capacity": ships.mining.capacity,
            "tools": ships.mining.tools,
            "methods": [m for m in METHODS if m in rules.tool_methods(ships.mining.tools)],
            "at": ships.mining.at,
        }
    if not fleet_configurations and (
        calibration is None
        or (
            (ring_role := role_contexts.get("ring_mining")) is not None
            and calibration.comparison_fingerprint != ring_role.fingerprint
        )
    ):
        calibration = scoring.calibrate(
            conn,
            rules,
            power=settings.power,
            mining_context=role_contexts.get("ring_mining"),
            include_market_facts=False,
        )
    # les boucles de puissance et le minage d'acquisition partent de tes systèmes et de leurs marchés : lus une fois
    if loop_context is None:
        loop_context = power_loops.LoopContext.load(
            conn,
            power=settings.power,
            required_pad=settings.required_pad,
            max_age_hours=settings.market_max_age_hours,
            now=now,
            closed=DAMAGED_STATION_STATES,
            ships=ships,
            selection=selection,
        )
    if role_contexts and role_loops is None:
        role_loops = {key: loop_context.for_role(context) for key, context in role_contexts.items()}
    if cargo_configurations is None:
        cargo_configurations = _cargo_configurations(role_snapshot, loop_context, role_loops)
    markets = None
    local_memo = {}
    if fleet_configurations:
        excluded = selection.excluded(address)
        ports = _fixed_markets(stations, excluded)
        markets = _DestinationMarkets(conn, ports, rules, settings, now, means)

    destination = _MiningDestination(
        system=system,
        stations=stations,
        bodies=bodies,
        summary=summary,
        notes=notes,
        markets=markets,
        memo=local_memo,
        role_metadata=role_metadata_cache,
    )

    def evaluate_configuration(configuration=None):
        ctx = configuration.context if configuration is not None else None
        selected_contexts = role_contexts
        # The destination facts and translated leaves are immutable inputs. Only the candidate's
        # mutable top-level collections are edited by the branch.
        output = candidate
        if ctx is not None:
            output = copy(candidate)
            for member in fields(candidate):
                value = getattr(candidate, member.name)
                if isinstance(value, (dict, list)):
                    setattr(output, member.name, value.copy())
            selected_contexts = {
                key: value for key, value in role_contexts.items() if key not in ("ring_mining", "planetary_mining")
            }
            selected_contexts[ctx.assignment] = ctx
            output.evidence["mining_capacity"] = ship_role_reader.effective_capacity(ctx)
            output.evidence["role_contexts"] = {
                **{
                    key: value
                    for key, value in output.evidence.get("role_contexts", {}).items()
                    if key in selected_contexts
                },
                ctx.assignment: _role_metadata(ctx),
            }
        return _evaluate_mining_plan(
            conn,
            output,
            destination,
            settings,
            rules,
            now,
            allowed=allowed,
            goals=goals,
            methods=configuration.methods if ctx else methods,
            calibration=configuration.calibration if ctx else calibration,
            carriers=carriers,
            means=means,
            squadron=squadron,
            activities=activities,
            loop_context=loop_context,
            selection=selection,
            role_loops=role_loops,
            cargo_configurations=cargo_configurations,
            role_contexts=selected_contexts,
            mining_configuration=ctx,
            ship=ctx.role.field("model").value if ctx else ships.mining.key if ships.mining else None,
            capacity=ship_role_reader.effective_capacity(ctx) if ctx else capacity,
            ship_labels=role_snapshot.ship_labels,
            activity_target_rules=activity_target_rules,
        )

    if not fleet_configurations:
        evaluation = evaluate_configuration()
        next(evaluation)
        result = next(evaluation)
        if {"ring_mining", "planetary_mining"}.intersection(role_snapshot.fleet_assignments):
            result.evidence["mining_ship_options"] = []
        return result

    # Each branch first produces its admitted mining rate. Only the winning branch
    # continues into the other activities, alternative sites and sheet explanations.
    system_reason = "system_excluded" if candidate.status == "exclu" else None
    blocks = activity_blocks(candidate, rules)
    if MINING_ACTIVITY in blocks and blocks[MINING_ACTIVITY][0] != ACQUISITION_MINING_BLOCK:
        system_reason = blocks[MINING_ACTIVITY][0]
    if MINING_ACTIVITY in followed_avoided(candidate, rules):
        system_reason = FOLLOWED_FACTION_AVOID
    ranked = []
    ground_routes = []
    best_evaluation = best_key = None
    for configuration in fleet_configurations:
        option = configuration.description.copy()
        reason = _fleet_skip(configuration, ports, markets, allowed) or system_reason
        distance = 0.0
        evaluation = None
        if reason is None:
            evaluation = evaluate_configuration(configuration)
            result, distance = next(evaluation)
            rate = result.merits_per_hour_est
            block = activity_blocks(result, rules).get(MINING_ACTIVITY)
            if block or result.status == "exclu" or not _mining_receipt_admits_decision(result.evidence, rate):
                rate = None
            if rate is None:
                reason = block[0] if block else "no_sale" if not result.best_station else "rate_unavailable"
            else:
                source = result.evidence.get("acquisition_source") or {}
                merit = result.merit_score or {}
                tons = merit.get("tons_per_hour") or {}
                local_trip = configuration.calibration.local_trip
                uses_local_trip = not source and result.best_method != "planetary" and (tons.get("value") or 0) > 0
                option.update(
                    method=result.best_method,
                    commodity=result.best_commodity,
                    station=result.best_station,
                    sell_price=result.best_sell_price,
                    quote=result.evidence.get("mining_quote"),
                    source_system=source.get("name") or result.system_name,
                    merits_per_hour=rate,
                    confidence=result.score_confidence,
                    throughput=tons.get("value"),
                    throughput_source=tons.get("source"),
                    loop_share=merit.get("loop_share"),
                    local_trip=asdict(local_trip) if uses_local_trip and local_trip is not None else None,
                )
                if merit.get("ground_placement"):
                    option["ground_placement"] = merit["ground_placement"].copy()
            if reason in (None, "rate_unavailable"):
                for route in result.evidence.get("ground_routes", ()):
                    item = {**route, "ship_fingerprint": option["fingerprint"]}
                    if option["equipment"] == "proposed" and item["merits_per_hour"] is not None:
                        item["score_confidence"] = "C"
                    ground_routes.append(item)
        option["reason"] = reason
        rate = option.get("merits_per_hour")
        key = (
            rate is None,
            -(rate or 0.0),
            reason == "laser_hotspot_absent",
            {"A": 0, "B": 1, "C": 2}.get(option.get("confidence"), 3),
            option["equipment"] == "proposed",
            distance,
            option["fingerprint"],
        )
        ranked.append((key, option))
        if evaluation is not None and (best_key is None or key < best_key):
            best_evaluation, best_key = evaluation, key
    if best_evaluation is None:
        best_evaluation = evaluate_configuration(fleet_configurations[0])
        next(best_evaluation)
    best = next(best_evaluation)
    options = [option for _, option in sorted(ranked, key=lambda item: item[0])]
    if options[0].get("merits_per_hour") is not None:
        best.evidence["activity_ships"][MINING_ACTIVITY] = options[0]
    else:
        best.evidence["activity_ships"].pop(MINING_ACTIVITY, None)
    best.evidence["best_ship_sort"] = _ship_sort_value(best.evidence["activity_ships"].get(best.best_activity))
    best.evidence["mining_ship_options"] = options
    if ground_routes:
        best.evidence["ground_routes"] = ground_routes
    else:
        best.evidence.pop("ground_routes", None)
    best.evidence["role_fingerprint"] = candidate.evidence.get("role_fingerprint") or ranking_role_fingerprint(
        role_snapshot
    )
    return best


@dataclass(slots=True)
class _MiningDestination:
    """The complete local evidence and per-destination caches shared by competing outfits."""

    system: sqlite3.Row | None
    stations: list[sqlite3.Row]
    bodies: list[dict[str, Any]]
    summary: trials.TrialSummary
    notes: list[dict[str, Any]]
    markets: _DestinationMarkets | None
    memo: dict
    role_metadata: dict


def _score_context(candidate, calibration, effect):
    """Apply local penalties and squadron advantages consistently to every activity."""
    address = candidate.system_address
    counted = candidate.penalties_apply
    return scoring.Context(
        activity=candidate.pp_activity,
        bonus=candidate.bonus,
        ssp=(candidate.ssp or candidate.ssp_estimated) if counted else None,
        bfp=(candidate.bfp or candidate.bfp_estimated) if counted else None,
        estimated=counted
        and bool((not candidate.ssp and candidate.ssp_estimated) or (not candidate.bfp and candidate.bfp_estimated)),
        readings=candidate.penalty_readings,
        # le rendement mesuré ici l'a été sur des ventes de sape (`score.calibrate`) : il porte des pénalités qui
        # ne pèsent plus quand le système a changé de main
        system_ratio=calibration.system_ratios.get(address) if counted else None,
        system_samples=calibration.system_samples.get(address, 0) if counted else 0,
        system_stale=calibration.stale_samples.get(address, 0) if counted else 0,
        vulnerability=candidate.vulnerability,
        ethos=candidate.ethos,
        merit_bonus=effect.merits,
        merit_bonus_label=effect.merit_label,
        target_power=candidate.controlling_power,
        donation_ratio=calibration.donation_ratios.get(address) if counted else None,
        donation_samples=calibration.donation_samples.get(address, 0) if counted else 0,
        donation_rate=calibration.donation_rates.get(address) if counted else None,
    )


def _set_system_factors(candidate, calibration, rules, settings, context):
    address = candidate.system_address
    base = scoring.coefficient_base(calibration, rules)
    system_rate = scoring.system_factor(context, calibration, rules, base)
    # The vulnerability and penalty product describes an undermining sale only.
    if candidate.pp_activity == "undermining":
        candidate.system_factor = system_rate["value"]
        candidate.system_factor_estimated = bool(system_rate["estimated"])
        candidate.system_factor_detail = system_rate["detail"]
    best_rate = scoring.max_system_factor(calibration, rules, settings.power, base)
    candidate.system_factor_max = best_rate["value"]
    candidate.system_factor_max_focused = best_rate["focused_value"]
    candidate.system_factor_max_label = best_rate["label"]
    if prose.is_structured():
        candidate.evidence["rate_reference"] = {"targets": best_rate["targets"], "ssp": "standard", "bfp": "standard"}
    candidate.sales_ratio = calibration.system_ratios.get(address)
    candidate.sales_samples = calibration.system_samples.get(address, 0)
    candidate.sales_stale = calibration.stale_samples.get(address, 0)
    candidate.donation_ratio = calibration.donation_ratios.get(address)
    candidate.donation_samples = calibration.donation_samples.get(address, 0)
    return base


def _evaluate_mining_plan(
    conn,
    candidate,
    destination,
    settings,
    rules,
    now,
    *,
    allowed,
    goals,
    methods,
    calibration,
    carriers,
    means,
    squadron,
    activities,
    loop_context,
    selection,
    role_loops,
    cargo_configurations,
    role_contexts,
    mining_configuration,
    ship,
    capacity,
    ship_labels,
    activity_target_rules,
):
    """Yield the outfit's final mining estimate, then finish its detailed sheet and other activities on demand."""
    address, name = candidate.system_address, candidate.system_name
    system, stations, bodies = destination.system, destination.stations, destination.bodies
    summary, notes = destination.summary, destination.notes
    local_memo, role_metadata_cache, markets = destination.memo, destination.role_metadata, destination.markets
    sites, ring_details = candidate.evidence["sites"], candidate.evidence["rings"]
    site_rings = [site for site in sites if site["class"]]
    site_classes = sorted({site["class"] for site in site_rings})
    system_classes = candidate.evidence["system_ring_classes"]
    prospecting, hotspots, hotspots_by_ring = (
        candidate.evidence[key] for key in ("prospecting", "hotspots", "hotspots_by_ring")
    )
    carrier_check = candidate.verification["carrier"]
    res_level, res_source, res_seen_at = candidate.res_level, candidate.res_source, candidate.res_seen_at
    mining_checks = len(candidate.checklist)
    learned_gain = {
        commodity: gain
        for commodity, gain in calibration.hotspot_gain.items()
        if calibration.hotspot_samples.get(commodity, 0) >= rules.score.min_samples
    }
    # En acquisition, le minerai se vend ici mais s'extrait dans un appui de ta puissance (règle du jeu, mesurée le
    # 02/10/2026) : la chaîne du minage prend les anneaux, les mesures et les sessions de l'appui retenu, les stations
    # d'ici, et la boucle entre les deux. Le minerai d'ici n'y entre pas : il ne paie rien.
    mining_summary, mining_name, mining_address = summary, name, address
    mining_summary_scope = "system"
    mining_notes = notes
    source: AcquisitionSource | None = None
    target_place = power_loops.Place(
        address,
        name,
        (float(system["x"]), float(system["y"]), float(system["z"]))
        if system is not None and system["x"] is not None
        else None,
        candidate.powerplay_state,
    )
    mining_ship = ship
    if candidate.pp_activity == "acquisition":
        if "acquisition_sources" not in local_memo:
            local_memo["acquisition_sources"] = acquisition_sources(target_place, loop_context.own, rules)
        source, blocked_why = _acquisition_choice(
            conn,
            candidate,
            target_place,
            stations,
            settings,
            rules,
            now,
            allowed,
            goals,
            methods,
            capacity,
            learned_gain,
            means,
            calibration,
            squadron,
            loop_context,
            mining_ship,
            role_contexts=role_contexts,
            role_metadata_cache=role_metadata_cache,
            markets=markets,
            sources=local_memo["acquisition_sources"],
        )
        if source is None:
            candidate.evidence["acquisition_block"] = blocked_why
        else:
            # les anneaux d'ici restent lisibles, sans mérite ; ceux de l'appui deviennent ceux où miner
            candidate.evidence["acquisition_source"] = {
                **source.describe(),
                "here_rings": ring_details,
                "here_hotspots_by_ring": hotspots_by_ring,
            }
            sites, ring_details, system_classes = source.sites, source.ring_details, source.system_classes
            site_rings = source.site_rings
            prospecting, hotspots, hotspots_by_ring = source.prospecting, source.hotspots, source.hotspots_by_ring
            mining_summary, mining_name, mining_address = source.summary, source.place.name, source.place.address
            mining_summary_scope = (
                source.selection_context.get("summary_scope") if isinstance(source.selection_context, Mapping) else None
            )
            mining_notes = source.notes
            candidate.evidence.update(
                rings=ring_details,
                system_ring_classes=system_classes,
                sites=sites,
                hotspots=hotspots,
                hotspots_by_ring=hotspots_by_ring,
                hotspot_survey_complete=_complete_hotspot_surveys(ring_details, hotspots_by_ring),
                prospecting=prospecting,
                bodies=list(source.bodies) if "planetary" in methods else [],
            )
            candidate.ring_classes = sorted({s["class"] for s in site_rings}) or system_classes
            candidate.site_summary = _site_summary(sites)
            candidate.prospect_summary = _prospect_summary(sites, prospecting, methods)
            candidate.site_names = [str(site["ring"]) for site in sites[:3] if site.get("ring")]
            candidate.planetary_summary = _planetary_summary(list(source.bodies)) if "planetary" in methods else None
            candidate.add_reason(acquisition_source_text(candidate.evidence["acquisition_source"]))
    if source is not None:
        options, has_market_data, rejected = _acquisition_options(
            conn,
            stations,
            settings,
            rules,
            source,
            now,
            allowed,
            goals,
            name,
            methods,
            capacity,
            learned_gain,
            means,
            excluded=selection.excluded(address),
            role_contexts=role_contexts,
            role_metadata_cache=role_metadata_cache,
            markets=markets,
        )
    else:
        options, has_market_data, rejected = _market_options(
            conn,
            stations,
            settings,
            rules,
            site_rings,
            system_classes,
            now,
            allowed,
            goals,
            name,
            prospecting,
            hotspots_by_ring,
            methods,
            bodies,
            ring_details,
            capacity,
            learned_gain,
            means=means,
            excluded=selection.excluded(address),
            role_contexts=role_contexts,
            role_metadata_cache=role_metadata_cache,
            markets=markets,
            extraction_address=address,
            unknown_sites=any(
                site.get("ring") and not is_belt(site["ring"]) and not site.get("class") for site in sites
            ),
        )
    candidate.evidence["rejected"] = rejected[:6]
    # prix relevés sous un autre état que celui d'aujourd'hui, ramenés au prix que cet état promet
    adjusted: dict[tuple[str, str], dict[str, Any]] = {}
    for option in options + rejected:
        info = sale_price_adjustment(option)
        if info:
            adjusted.setdefault(
                (str(option["station"]), str(option["commodity"])),
                {"station": option["station"], "commodity": option["commodity"], "observed_at": option["observed_at"]}
                | info,
            )
    candidate.evidence["state_prices"] = sorted(adjusted.values(), key=lambda a: -int(a["seen_price"]))[:8]
    if calibration is None:
        calibration = scoring.calibrate(conn, rules, power=settings.power, include_market_facts=False)
    # avantages d'escadron actifs ici : le principal partout, celui de faction dans les systèmes de ta faction — les
    # fragments là où l'on extrait (l'appui en acquisition), les mérites là où l'on vend ; les mesures en sont
    # débarrassées là et quand ils valaient (`score.calibrate`, `site_fragments`), ils s'ajoutent donc toujours
    effect = squadron_effects(
        squadron,
        rules,
        system_faction=candidate.controlling_faction,
        mining_faction=source.faction if source is not None else _SAME_PLACE,
    )
    merit_multiplier = candidate.vulnerability * candidate.ethos * (1.0 + effect.merits)
    if effect.notes:
        candidate.evidence["squadron"] = {
            "principal": (squadron or {}).get("principal"),
            "faction_advantage": (squadron or {}).get("faction_advantage"),
            "faction": (squadron or {}).get("faction"),
            "fragments": effect.fragments,
            "merits": effect.merits,
            "notes": list(effect.notes),
        }
    coproducts = _coproduct_sales(rejected)
    for option in (*options, *coproducts):
        option["merits_per_ton"] = scoring.option_merits_per_ton(
            option.get("sell_price"),
            calibration,
            rules,
            candidate.bonus,
            merit_multiplier,
            activity=candidate.pp_activity,
        )
    if source is None and "mined_rings" not in local_memo:
        local_memo["mined_rings"] = _mined_rings(conn, address, rules.score.min_session_seconds)
    mined_rings = source.measured_rings if source is not None else local_memo["mined_rings"]
    options, weak_rings = _apply_ring_measurements(
        options,
        rules.verification,
        calibration.plain_presence,
        mined_rings,
        _unrated(calibration, rules, source.summary if source is not None else summary),
    )
    # hors sape, le contexte ne porte aucune pénalité : un relevé ancien ne pèse pas (`score.penalty_factor`)
    context = _score_context(candidate, calibration, effect)

    if source is None and "site_fragments" not in local_memo:
        local_memo["site_fragments"] = site_fragments(conn, address, squadron, rules)
    fragments = source.fragments if source is not None else local_memo["site_fragments"]

    def sale_inputs(
        option: Mapping[str, Any] | None,
        basket: scoring.Factor | None,
        hold: int | None,
        measured: trials.TrialSummary,
    ) -> dict[str, Any]:
        sale = option or {}
        return {
            "basket": basket,
            "old_quote": bool(sale.get("old_quote")),
            "hotspot": bool(sale.get("hotspot")) if option is not None else None,
            "hotspot_share": sale.get("hotspot_share"),
            "fragments_bonus": effect.fragments,
            "fragments_label": effect.label,
            "commodity": sale.get("commodity"),
            "ring_class": sale.get("site_class"),
            "presence": _plain_presence_of(sale) if option is not None else None,
            "site_fragments": (
                fragments
                if source
                else _extraction_fragments(
                    conn, address, sale.get("method"), measured, fragments, local_memo, squadron, rules
                )
            ),
            "site_name": source.label if source is not None else None,
            "capacity": hold,
            "trip": rhino_trip(calibration.loops.mining, address, sale.get("commodity"))
            if source is None and option is not None and _ground(sale)
            else None,
            "ground_seen": _ground_seen_input(option),
            "ground_rigs": sale.get("ground_rigs"),
            "ground_placement_unmeasured": _unmeasured_ground_placement(sale),
            "ground_reference": (
                (source.selection_context or {}).get("ground_reference")
                if source is not None and _ground(sale)
                else _ground_reference(conn, address, sale, summary, rules, loop_context.memo)
            ),
        }

    comparable_sales = _consistent_sales(options)
    all_sales = _consistent_sales([*options, *coproducts]) if coproducts else comparable_sales
    sale_pools = _sale_pools(all_sales, role_contexts, settings, rules)
    local_estimates: dict[int, scoring.MeritScore] = {}

    def local_score(sale: dict[str, Any]) -> scoring.MeritScore:
        key = id(sale)
        if key not in local_estimates:
            ground = _ground(sale)
            role = role_contexts.get("planetary_mining" if ground else "ring_mining") if role_contexts else None
            hold = ship_role_reader.effective_capacity(role) if role else capacity
            measured, mix = summary, None
            core = sale.get("method") in scoring.SEPARATE_ASTEROID_METHODS
            if summary.sessions or (summary.sales and sale.get("method") == "laser"):
                measured, _, with_basket = _local_summary(
                    conn,
                    address,
                    sale,
                    summary,
                    rules,
                    loop_context.memo if ground else local_memo,
                    history=calibration.loops.mining.extraction_history,
                )
                if with_basket and not core:
                    mix = _basket(measured, sale_pools[ground], selected=sale)
            local_estimates[key] = scoring.score_candidate(
                sale["sell_price"],
                sale.get("method"),
                measured,
                calibration,
                rules,
                context,
                role_context=role,
                describe_cycle=False,
                local_rate_established=not core,
                loop_established=not core,
                basket_established=not core,
                **sale_inputs(sale, mix, hold, measured),
            )
        return local_estimates[key]

    usable = [o for o in options if o["usable"]]
    # With explicit laser targets the per-system survey already tested every
    # selected mineral, including ones with no quote. Acquisition uses the support.
    if (
        (not allowed or candidate.mining_methods != ["laser"] or source is not None)
        and coproducts
        and not usable
        and not any(o.get("method_unknown") and o.get("market_usable") for o in options)
    ):
        candidate.evidence["laser_hotspot_absent"] = True
    chosen = usable[0] if usable else None
    if source is not None and source.sale:
        chosen = next((o for o in usable if _sale_key(o) == source.sale), None)
    elif source is None and len(usable) > 1:
        contenders = _local_sale_contenders(comparable_sales)
        if len(contenders) == 1:
            chosen = contenders[0]
        elif contenders:
            chosen = contenders[0]
            best_hourly = -1.0
            for sale in contenders:
                estimate = local_score(sale)
                if estimate.merits_per_hour is None:
                    continue
                hourly = _hourly_at_demand(estimate.merits_per_hour, sale)
                if hourly is not None and hourly > best_hourly:
                    best_hourly, chosen = hourly, sale
    if chosen is not None and chosen is not usable[0]:
        options.remove(chosen)
        options.insert(options.index(usable[0]), chosen)
        usable = [o for o in options if o["usable"]]
    first = usable[0] if usable else None
    basket_known = True
    if source is None and first is not None:
        mining_summary, mining_summary_scope, basket_known = _local_summary(
            conn,
            address,
            first,
            summary,
            rules,
            loop_context.memo if _ground(first) else local_memo,
            history=calibration.loops.mining.extraction_history,
        )
    elif source is not None and first is not None:
        basket_known = not _ground(first) or source.focus == first.get("commodity")
    basket_where = prose.text(N_("à {0}"), _rank_native(mining_name, "")) if source is not None else None
    selected_pool = sale_pools[_ground(first)] if first else comparable_sales
    basket_receipts: list[dict[str, Any]] = []
    basket = (
        _basket(
            mining_summary,
            selected_pool,
            basket_where,
            receipt=basket_receipts,
            selected=first if source is None else None,
        )
        if basket_known
        else None
    )
    selected_mining_context = (
        role_contexts.get("planetary_mining" if usable and _ground(usable[0]) else "ring_mining")
        if role_contexts
        else None
    )
    if mining_configuration is not None:
        selected_mining_context = mining_configuration
    if selected_mining_context is not None:
        capacity = ship_role_reader.effective_capacity(selected_mining_context)
        candidate.evidence["mining_capacity"] = capacity
        candidate.evidence["mining_role"] = _role_metadata(selected_mining_context)
    if source is not None and usable:
        selection = source.selection_receipt
        outcome = selection.get("outcome") if isinstance(selection, Mapping) else None
        proof = _basket_option_receipt(chosen) if chosen is not None else None
        planned = outcome.get("plan") if isinstance(outcome, Mapping) else None
        matching = [item for item in options if chosen is not None and _sale_key(item) == _sale_key(chosen)]
        if (
            chosen is not None
            and basket_known
            and isinstance(selection, Mapping)
            and selection.get("source_address") == mining_address == source.place.address
            and selection.get("summary_scope") == mining_summary_scope
            and isinstance(outcome, Mapping)
            and outcome.get("state") != "unavailable"
            and outcome.get("selected") == proof
            and isinstance(planned, Mapping)
            and planned.get(str(chosen.get("commodity"))) == proof
            and str(chosen.get("commodity")) in _basket_refined(mining_summary)
            and type(chosen.get("market_id")) is int
            and chosen["market_id"] > 0
            and len(matching) == 1
            and matching[0] is chosen
        ):
            basket_receipts.clear()
            basket = _basket(mining_summary, selected_pool, basket_where, receipt=basket_receipts, selected=chosen)
    no_sale_station: str | None = None  # aucune station vendable, mais une activité cochée s'en passe : jugé plus bas
    stationless: list[str] = []
    # sans station vendable : (cause, activités qui gardent le système sans condition, activités sans station à juger
    # sur leur rendement) ; None quand une station convient
    station_free_rule: tuple[str, list[str], list[str]] | None = None
    station_free_excluded = False
    if not stations:
        candidate.add_reason(prose.text(N_("aucune station connue")))
        candidate.add_check(
            prose.text(N_("stations et pads (`emerit enrich`)")),
            label=prose.text(N_("stations et pads")),
            kind="stations",
            automatic=True,
            commands=("emerit enrich",),
        )
    elif not any(
        not s["is_carrier"]
        and not s["is_stronghold_carrier"]
        and s["max_pad"] in PAD_RANK
        and PAD_RANK[s["max_pad"]] >= PAD_RANK[settings.required_pad]
        for s in stations
    ):
        # sans station vendable, il n'y a rien à miner ici — mais les primes, elles, paient au kill : un système
        # à RES où la chasse rapporte reste un candidat, avec sa raison (22/09/2026)
        hunt = rules.activities.get("bounty_hunting")
        hunt_keeps = (
            bool(candidate.system_res_level or candidate.evidence.get("navigation_beacon") or candidate.population)
            and hunt is not None
            and hunt.pays(candidate.pp_activity, candidate.controlling_power)
        )
        hunts_here = "bounty_hunting" in activities and hunt_keeps
        # System-wide activities still qualify a destination when enabled and payable.
        station_free = [
            key
            for key in sorted(rules.activities)
            if key != "bounty_hunting"
            and not rules.activities[key].needs
            and rules.activities[key].pays(candidate.pp_activity, candidate.controlling_power)
        ]
        stationless = [key for key in station_free if key in activities]
        no_station = prose.text(
            N_("aucune station hors carrier avec pad ≥ {0}"), _rank_native(settings.required_pad, "")
        )
        # ce qui garderait le système avec d'autres cases, pour qu'un reclassement sache quand il faut le réévaluer
        # (`station_free_flips`) : les primes où elles paient, les activités sans station qui y ont un rendement
        station_free_rule = (no_station, ["bounty_hunting"] if hunt_keeps else [], station_free)
        if hunts_here:
            candidate.add_reason(
                prose.text(
                    N_("{0} : rien à vendre ici, mais les primes se paient à la destruction"),
                    _rank_native(no_station, ""),
                )
            )
        elif stationless:
            no_sale_station = no_station
        else:
            station_free_excluded = "exclusion" not in candidate.evidence
            _exclude(candidate, no_station)
    elif not has_market_data:
        candidate.add_reason(prose.text(N_("aucun ordre d'achat connu pour les marchandises minables")))
        candidate.add_check(
            prose.text(N_("prix et demande (`emerit enrich` ou `emerit markets`)")),
            label=prose.text(N_("prix et demande")),
            kind="orders",
            automatic=True,
            commands=("emerit enrich", "emerit markets"),
        )
    elif not usable and (weak_rings or not candidate.evidence.get("laser_hotspot_absent")):
        if weak_rings:
            _exclude(
                candidate,
                prose.add(
                    prose.text(N_("teneur mesurée trop faible : ")), _joined(prose.text(N_(" ; ")), weak_rings.values())
                ),
                first=True,
            )
        elif any(o.get("method_unknown") and o.get("market_usable") for o in options):
            candidate.add_reason(prose.text(N_("marché connu ; site ou méthode de minage à confirmer")))
            candidate.add_check(prose.text(N_("site ou méthode de minage à confirmer")), kind="prospect")
        elif rejected and not options:
            body_classes = sorted({b["class"] for b in bodies if b.get("class")})
            if site_classes:
                site_text = prose.text(N_("l'anneau du site ({0})"), _rank_native(_labels(site_classes), ""))
            elif body_classes:
                site_text = prose.text(N_("les corps posables ({0})"), _rank_native(_body_labels(body_classes), ""))
            else:
                site_text = prose.text(N_("le site"))
            candidate.add_reason(
                prose.text(
                    N_("seules des marchandises incompatibles avec {0} sont achetées : {1}"),
                    _rank_native(site_text, ""),
                    _rank_native(_joined(", ", (prose.term("commodity", o["commodity"]) for o in rejected[:4])), ""),
                )
            )
            candidate.add_check(
                prose.text(N_("prix et demande d'un minerai compatible avec {0}"), _rank_native(site_text, "")),
                kind="orders",
                automatic=True,
            )
        else:
            candidate.add_reason(prose.text(N_("aucun ordre d'achat utilisable pour ce minerai et ce vaisseau")))
            candidate.add_check(prose.text(N_("prix et demande à jour")), kind="orders", automatic=True)
    if usable:
        best = usable[0]
        candidate.best_commodity = best["commodity"]
        candidate.best_sell_price = best["sell_price"]
        candidate.evidence["mining_quote"] = {
            key: best.get(key)
            for key in (
                "market_id",
                "station",
                "commodity",
                "direct_price",
                "observed_at",
                "confirmed_at",
                "source",
                "sell_price",
                "sibling_price",
                "state_price",
                "price_decay",
            )
        }
        if best.get("prior_measured_at"):
            candidate.evidence["mining_quote"]["prior_measured_at"] = best["prior_measured_at"]
        candidate.best_demand = best["demand"]
        if best.get("laser_hotspot_status"):
            candidate.evidence["mining_quote"].update(
                site=best.get("site"),
                laser_hotspot_status=best["laser_hotspot_status"],
                any_hotspot=bool(best.get("any_hotspot")),
            )
        candidate.best_station = best["station"]
        candidate.best_station_pad = best["pad"]
        candidate.station_state = best.get("station_state")
        if best.get("state_conflict_at"):
            candidate.evidence["mining_quote"]["state_conflict_at"] = best["state_conflict_at"]
            candidate.add_reason(prose.text(BGS_STATE_CONFLICT))
        candidate.station_economy = best.get("station_economy")
        candidate.station_status = best.get("station_status")
        candidate.evidence["station_states"] = best.get("station_states")
        candidate.evidence["station_state_at"] = best.get("station_state_at")
        candidate.evidence["station_faction"] = best.get("station_faction")
        # la date de ton dernier relevé du prix, inchangé (`confirmed_at`), pas celle de sa première apparition : la
        # fiche datait « il y a 2 j » un prix relu le jour même (02/10/2026)
        candidate.best_price_observed_at = best.get("confirmed_at") or best["observed_at"]
        # The original confirmation date remains independent of any projected price.
        stale = age_hours(now, candidate.best_price_observed_at)
        if best.get("sibling_price"):
            candidate.add_reason(sibling_price_text(best["sibling_price"], now))
            candidate.add_check(
                prose.text(
                    N_("prix estimé d'après une station sœur (même faction, même état), à confirmer à l'amarrage")
                )
            )
        elif best.get("state_price"):
            candidate.add_reason(state_price_text(sale_price_adjustment(best)))
            candidate.add_check(
                prose.text(N_("prix attendu d'après l'état BGS de la faction de la station, à confirmer à l'amarrage"))
            )
        elif best.get("price_decay"):
            candidate.add_reason(price_decay_text(best["price_decay"]))
            candidate.add_check(prose.text(N_("prix attendu d'après l'âge du relevé, à confirmer à l'amarrage")))
        elif stale is not None and stale > settings.market_fresh_hours:
            if (validity := ranking_refresh.observing.get()) is not None:
                _observe_rounded_age(validity, stale, 24)
            candidate.add_check(
                prose.text(
                    N_("prix à confirmer à l'amarrage : plus revu depuis {0} j"), _rank_native(stale / 24, ".0f")
                ),
                label=prose.text(N_("prix à confirmer à l'amarrage")),
                detail=prose.text(N_("plus revu depuis {0} j"), _rank_native(stale / 24, ".0f")),
            )
        candidate.score = float(best["sell_price"] or 0)
        candidate.community_goal = best.get("community_goal")
        candidate.best_method = best.get("method")
        prospect = best.get("prospect")
        candidate.prospected = prospect["asteroids"] if prospect else 0
        candidate.best_share = prospect["share"] if prospect and prospect["hits"] else None
        is_core = best.get("method") == "core"
        planetary_best = best.get("method") == "planetary"
        candidate.best_prior = best.get("prior") if candidate.best_share is None else None
        candidate.best_hotspot = bool(best.get("hotspot")) and best.get("laser_hotspot_status") != "unknown"
        candidate.site_kind = "body" if planetary_best else "ring"
        # When a site has no named hotspot or measurement, list the rings whose classes support the method and
        # commodity.
        fit_rings = [] if best.get("site") or planetary_best else fitting_rings(best, ring_details, rules)
        if best.get("laser_hotspot_status") == "unknown" and best.get("site"):
            fit_rings = best.get("laser_check_rings") or [best["site"]]
        candidate.evidence["target_rings"] = fit_rings  # surlignés dans le tableau des anneaux de la fiche
        if best.get("laser_hotspot_status") == "unknown" and not best.get("hotspot_body") and best.get("site"):
            location = _rank_native(_or_list(fit_rings), "")
            check = (
                prose.text(N_("scanner {0} au DSS pour y rechercher un hotspot"), location)
                if best.get("any_hotspot")
                else prose.text(
                    N_("scanner {0} au DSS pour y rechercher un hotspot de {1}"),
                    location,
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                )
            )
            candidate.add_check(check, kind="prospect")
        if planetary_best:
            _planetary_checks(candidate, best, rules, mining_summary)
        elif prospect and prospect["hits"] and prospect["asteroids"] < rules.verification.prospect_min_asteroids:
            what = prose.text(N_("cœurs de")) if is_core else prose.text(N_("teneur en"))
            candidate.add_check(
                prose.plural_text(
                    Nn_(
                        "{0} {1} sur {2} : {3}/{4} astéroïde(s) seulement, en prospecter encore {5}",
                        "{0} {1} sur {2} : {3}/{4} astéroïde(s) seulement, en prospecter encore {5}",
                    ),
                    prose.count_ref(4),
                    _rank_native(what, ""),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(prospect["ring"], ""),
                    _rank_native(prospect["hits"], ""),
                    _rank_native(prospect["asteroids"], ""),
                    _rank_native(rules.verification.prospect_min_asteroids - prospect["asteroids"], ""),
                ),
                label=prose.text(
                    N_("{0} {1} sur {2}"),
                    _rank_native(what, ""),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(prospect["ring"], ""),
                ),
                detail=prose.plural_text(
                    Nn_(
                        "{0}/{1} astéroïde(s) seulement, en prospecter encore {2}",
                        "{0}/{1} astéroïde(s) seulement, en prospecter encore {2}",
                    ),
                    prose.count_ref(1),
                    _rank_native(prospect["hits"], ""),
                    _rank_native(prospect["asteroids"], ""),
                    _rank_native(rules.verification.prospect_min_asteroids - prospect["asteroids"], ""),
                ),
                kind="prospect",
            )
        elif prospect and prospect["hits"] and is_core:
            candidate.add_check(
                prose.plural_text(
                    Nn_(
                        "cœurs de {0} repérés sur {1} : {2}/{3} astéroïdes prospectés",
                        "cœurs de {0} repérés sur {1} : {2}/{3} astéroïdes prospectés",
                    ),
                    prose.count_ref(3),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(prospect["ring"], ""),
                    _rank_native(prospect["hits"], ""),
                    _rank_native(prospect["asteroids"], ""),
                ),
                label=prose.text(
                    N_("cœurs de {0} repérés sur {1}"),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(prospect["ring"], ""),
                ),
                detail=prose.plural_text(
                    Nn_("{0}/{1} astéroïdes prospectés", "{0}/{1} astéroïdes prospectés"),
                    prose.count_ref(1),
                    _rank_native(prospect["hits"], ""),
                    _rank_native(prospect["asteroids"], ""),
                ),
                verified=True,
            )
        elif prospect and prospect["hits"]:
            candidate.add_check(
                prose.plural_text(
                    Nn_(
                        "teneur en {0} mesurée sur {1} : {2}/{3} astéroïdes, {4} % en moyenne",
                        "teneur en {0} mesurée sur {1} : {2}/{3} astéroïdes, {4} % en moyenne",
                    ),
                    prose.count_ref(3),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(prospect["ring"], ""),
                    _rank_native(prospect["hits"], ""),
                    _rank_native(prospect["asteroids"], ""),
                    _rank_native(prospect["mean"], ".0f"),
                ),
                label=prose.text(
                    N_("teneur en {0} mesurée sur {1}"),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(prospect["ring"], ""),
                ),
                detail=prose.plural_text(
                    Nn_("{0}/{1} astéroïdes, {2} % en moyenne", "{0}/{1} astéroïdes, {2} % en moyenne"),
                    prose.count_ref(1),
                    _rank_native(prospect["hits"], ""),
                    _rank_native(prospect["asteroids"], ""),
                    _rank_native(prospect["mean"], ".0f"),
                ),
                verified=True,
            )
        elif best.get("hotspot") or best.get("hotspot_body"):
            # A body-level survey leaves the host ring uncertain. Only a ring survey can confirm which ring holds the
            # hotspot.
            if best.get("hotspot_body"):
                share = best.get("hotspot_share")
                where = _or_list(best.get("laser_check_rings") or [best["site"]])
                chance = (
                    prose.text(N_(", {0} de chances d'après les relevés par anneau"), _rank_native(float(share), ".0%"))
                    if share and not best.get("hotspot_shared")
                    else ""
                )
                others = (
                    prose.text(N_(" (plusieurs anneaux du corps pourraient le porter)"))
                    if best.get("hotspot_shared")
                    else ""
                )
                candidate.add_check(
                    prose.text(
                        N_(
                            "hotspot {0} relevé sur le corps (Spansh), pas par anneau : scanner le "
                            "corps au DSS pour confirmer qu'il est sur {1}{2}{3}"
                        ),
                        _rank_native(prose.term("commodity", best["commodity"]), ""),
                        _rank_native(where, ""),
                        _rank_native(chance, ""),
                        _rank_native(others, ""),
                    ),
                    label=prose.text(
                        N_("hotspot {0} relevé sur le corps (Spansh), pas par anneau"),
                        _rank_native(prose.term("commodity", best["commodity"]), ""),
                    ),
                    detail=prose.text(
                        N_("scanner le corps au DSS pour confirmer qu'il est sur {0}{1}{2}"),
                        _rank_native(where, ""),
                        _rank_native(chance, ""),
                        _rank_native(others, ""),
                    ),
                )
            else:
                candidate.add_check(
                    prose.text(
                        N_("hotspot {0} sur {1}"),
                        _rank_native(prose.term("commodity", best["commodity"]), ""),
                        _rank_native(best["site"], ""),
                    ),
                    verified=True,
                )
        elif best["ring_compatible"] is not None and best.get("method") in {"abrasion", "subsurface"}:
            where = best.get("site") or _or_list(fit_rings) or prose.text(N_("l'anneau où tu descendras"))
            candidate.add_check(
                prose.text(
                    N_("Vérifier les gisements de {0} sur {1} avec l’outil choisi."),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(where, ""),
                )
            )
        elif best["ring_compatible"] is not None:
            where = best.get("site") or _or_list(fit_rings) or prose.text(N_("l'anneau où tu descendras"))
            what = prose.text(N_("cœurs de")) if is_core else prose.text(N_("teneur en"))
            action = prose.text(N_("à repérer")) if is_core else prose.text(N_("à vérifier"))
            candidate.add_check(
                prose.plural_text(
                    Nn_(
                        "{0} {1} sur {2} {3} (prospecter au moins {4} astéroïdes)",
                        "{0} {1} sur {2} {3} (prospecter au moins {4} astéroïdes)",
                    ),
                    prose.count_ref(4),
                    _rank_native(what, ""),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(where, ""),
                    _rank_native(action, ""),
                    _rank_native(rules.verification.prospect_min_asteroids, ""),
                ),
                label=prose.text(
                    N_("{0} {1} sur {2} {3}"),
                    _rank_native(what, ""),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                    _rank_native(where, ""),
                    _rank_native(action, ""),
                ),
                detail=prose.plural_text(
                    Nn_("prospecter au moins {0} astéroïdes", "prospecter au moins {0} astéroïdes"),
                    prose.count_ref(0),
                    _rank_native(rules.verification.prospect_min_asteroids, ""),
                ),
                kind="prospect",
            )
        if weak_rings:
            # « mis de côté », pas « écarté » : ce mot est celui du statut, et le système, lui, ne l'est pas
            rings = (
                prose.text(N_("anneau mis de côté")) if len(weak_rings) == 1 else prose.text(N_("anneaux mis de côté"))
            )
            candidate.add_reason(
                prose.add(
                    prose.text(N_("{0}, teneur mesurée trop faible : "), _rank_native(rings, "")),
                    _joined(prose.text(N_(" ; ")), weak_rings.values()),
                )
            )
        unknown_sites = [s["ring"] for s in sites if not s["class"]]
        if planetary_best:
            pass  # la classe de l'anneau ne compte pas pour un site au sol
        elif best["ring_compatible"] is None:
            candidate.add_check(
                prose.text(N_("classe de l'anneau (`emerit enrich`)")),
                label=prose.text(N_("classe de l'anneau")),
                kind="ring_class",
                automatic=True,
                commands=("emerit enrich",),
            )
        elif site_rings:
            if unknown_sites:
                candidate.add_check(
                    prose.text(
                        N_("classe de {0} inconnue (`emerit enrich`)"), _rank_native(_joined(", ", unknown_sites), "")
                    ),
                    label=prose.text(N_("classe de {0} inconnue"), _rank_native(_joined(", ", unknown_sites), "")),
                    kind="ring_class",
                    automatic=True,
                    commands=("emerit enrich",),
                )
        elif unknown_sites:
            candidate.add_check(
                prose.text(
                    N_("classe de l'anneau du site ({0}) inconnue : scan du corps ou `emerit enrich`"),
                    _rank_native(_joined(", ", unknown_sites), ""),
                ),
                label=prose.text(
                    N_("classe de l'anneau du site ({0}) inconnue"), _rank_native(_joined(", ", unknown_sites), "")
                ),
                kind="ring_class",
                automatic=True,
                commands=("emerit enrich",),
            )
        elif not best.get("site") and len(system_classes) > 1 and not fit_rings:
            # aucun anneau désigné, ni par un hotspot ni par une mesure : la marchandise n'est peut-être pas
            # sur l'anneau où tu descendras. Rien à voir avec le RES, qui n'est qu'un bonus de fragments.
            candidate.add_check(
                prose.text(
                    N_(
                        "anneau visé inconnu, anneaux {0} présents : vérifier sur place que "
                        "{1} est sur l'anneau où tu descends"
                    ),
                    _rank_native(_labels(system_classes), ""),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                ),
                label=prose.text(
                    N_("anneau visé inconnu, anneaux {0} présents"), _rank_native(_labels(system_classes), "")
                ),
                detail=prose.text(
                    N_("vérifier sur place que {0} est sur l'anneau où tu descends"),
                    _rank_native(prose.term("commodity", best["commodity"]), ""),
                ),
            )
        if candidate.community_goal:
            goal = candidate.community_goal
            candidate.add_reason(
                prose.text(
                    N_(
                        "objectif communautaire « {0} » à {1} jusqu'au {2} UTC : prix "
                        "probablement dopé, effet sur les mérites à mesurer sur une petite "
                        "vente"
                    ),
                    _rank_native(goal.get("title") or "?", ""),
                    _rank_native(best["station"], ""),
                    _rank_native(trials.fmt_stamp(goal.get("expiry")), ""),
                )
            )
    if rejected:
        shown: list[str] = []
        # une fois par marchandise, avec sa raison (anneau incompatible, absente des prospections) ; `label` et non
        # `name`, qui porte le nom du système jusqu'à la fin de la fonction
        groups: dict[Any, list[Any]] = {}
        group_messages: dict[Any, Any] = {}
        for option in rejected:
            # Preserve the native once-per-commodity reader/criterion; the
            # emitted term is explicit only after this one historical read.
            commodity_key = option["commodity"]
            label = terms.term("commodity", commodity_key)
            if label in shown:
                continue
            shown.append(label)
            reason = option.get("reason") or "?"
            identity = reason.group_key if type(reason) is _RankReason else str(reason)
            group_messages.setdefault(identity, reason)
            emitted = (
                prose.owned(Term("commodity", commodity_key))
                if prose.is_structured() and type(commodity_key) is str
                else label
            )
            groups.setdefault(identity, []).append(
                prose.text(N_("{0} {1}"), _rank_native(emitted, ""), _rank_native(option["sell_price"], ""))
            )
            if len(shown) == 3:
                break
        # regroupé par motif : le motif nomme la méthode et l'anneau qu'il faudrait, il ne se répète pas
        parts = [
            prose.text(
                N_("{0} ({1})"), _rank_native(_joined(", ", names), ""), _rank_native(group_messages[identity], "")
            )
            for identity, names in groups.items()
        ]
        candidate.add_reason(
            prose.add(prose.text(N_("mis de côté : ")), _joined(prose.text(N_(" ; ")), parts)), kind="set_aside"
        )
    candidate.alternatives = _sale_preview(options, repo.CANDIDATE_SALE_ALTERNATIVES)
    ring_options = _ring_options(options, weak_rings)
    candidate.evidence["ring_options"] = ring_options
    candidate.evidence["weak_rings"] = weak_rings
    prices: dict[str, int] = {}
    for option in [*options, *rejected]:  # prix local, même hors critères ou hors anneau du site
        prices[option["commodity"]] = max(prices.get(option["commodity"], 0), int(option.get("sell_price") or 0))
    spots: list[dict[str, Any]] = []
    for key, entry in hotspots_by_ring.items():
        for commodity, count in (entry.get("signals") or {}).items():
            if entry.get("scope") == "body" and any(
                other.startswith(key + " ") and commodity in (direct.get("signals") or {})
                for other, direct in hotspots_by_ring.items()
            ):
                continue
            if commodity not in rules.asteroid:
                continue
            spots.append(
                {
                    "commodity": commodity,
                    "ring": entry.get("ring"),
                    "count": int(count),
                    "price": prices.get(commodity),
                    "scope": entry.get("scope"),
                }
            )
    spots.sort(key=lambda s: (-(s["price"] or 0), -s["count"], s["commodity"]))
    candidate.evidence["hotspot_list"] = spots[:12]
    candidate.evidence["hotspot_best"] = next((s for s in spots if s["price"]), None)
    overlaps = _certain_overlaps(
        sites,
        mining_notes,
        [],  # Event counts cannot establish the distinct-asteroid proof threshold.
        ring_details,
        hotspots_by_ring,
        rules,
        mining_name,
        prices,
    )
    candidate.evidence["overlaps"] = overlaps[:8]
    candidate.evidence["overlap_best"] = next((o for o in overlaps if o["price"]), None)

    # score v1 : mérites par heure théoriques, facteur par facteur
    if calibration is None:
        calibration = scoring.calibrate(conn, rules, power=settings.power, include_market_facts=False)
    base = _set_system_factors(candidate, calibration, rules, settings, context)
    score_inputs = sale_inputs(usable[0] if usable else None, basket, capacity, mining_summary)
    separate_method_rate = candidate.best_method in scoring.SEPARATE_ASTEROID_METHODS
    if separate_method_rate:
        score_inputs["basket"] = None
    method_unknown = not usable and any(o.get("method_unknown") for o in options)
    valuation_receipts: list[str] = []
    loop_note_receipts: list[int | None] = []
    merit = scoring.score_candidate(
        candidate.best_sell_price,
        candidate.best_method,
        mining_summary,
        calibration,
        rules,
        context,
        role_context=selected_mining_context,
        method_established=not method_unknown,
        local_rate_established=not separate_method_rate,
        loop_established=not separate_method_rate,
        basket_established=not separate_method_rate,
        valuation_receipt=valuation_receipts,
        loop_note_receipt=loop_note_receipts,
        **score_inputs,
    )
    if method_unknown:
        merit = replace(
            merit,
            merits_per_ton=scoring.Factor(None, None, prose.text(N_("site ou méthode de minage à confirmer"))),
        )
    final_loop_factor: scoring.Factor | None = None
    final_loop_context: dict[str, Any] | None = None
    if source is not None:
        # la boucle d'acquisition : remplir la soute à l'appui, à ce débit, puis l'aller-retour jusqu'ici ; les drones
        # se rachètent à la station du plan de vente que le choix de l'appui a retenue (`_rearm_sale`)
        rebuy: Mapping[str, Any] | None = usable[0] if usable else None
        if source.restock is not None:
            rebuy = {"station": source.restock[0], "rearm": source.restock[1]}
        final_loop_context = {
            "source": source.place,
            "target": target_place,
            "summary": mining_summary,
            "rules": rules,
            "measures": calibration.loops,
            "role": selected_mining_context,
            "work": merit.rhino,
            "rate": merit.tons_per_hour.value,
            "capacity": capacity,
            "ship": mining_ship,
            "commodity": source.focus or (str(usable[0]["commodity"]) if usable else None),
            "method": usable[0].get("method") if usable else None,
            "discount": synthesis_discount(squadron, rules),
        }
        loop_factor = acquisition_loop(
            merit.tons_per_hour.value,
            capacity,
            source,
            target_place,
            calibration.loops,
            mining_ship,
            rules=rules,
            sale=rebuy,
            discount=synthesis_discount(squadron, rules),
            commodity=source.focus or (str(usable[0]["commodity"]) if usable else None),
            method=usable[0].get("method") if usable else None,
            work=merit.rhino,
            role_context=selected_mining_context,
            route_markets=(source.selection_context or {}).get("route_markets", ()),
            extraction_site=usable[0].get("site") if usable else None,
            precise_ground_share=bool(first and _ground(first) and not first.get("ground_rigs")),
        )
        final_loop_factor = loop_factor
        if loop_factor is not None:
            merit = scoring.score_candidate(
                candidate.best_sell_price,
                candidate.best_method,
                mining_summary,
                calibration,
                rules,
                context,
                loop=loop_factor,
                **score_inputs,
                role_context=selected_mining_context,
                local_rate_established=not separate_method_rate,
                loop_established=not separate_method_rate,
                basket_established=not separate_method_rate,
                valuation_receipt=valuation_receipts,
                loop_note_receipt=loop_note_receipts,
            )
        elif selected_mining_context is not None and not selected_mining_context.role.legacy:
            merit = replace(
                merit,
                merits_per_hour=None,
                merits_per_hour_mining=merit.merits_per_hour_mining if separate_method_rate else None,
                confidence=None,
            )
        if loop_factor is None:
            merit = replace(
                merit,
                confidence="C" if merit.merits_per_hour is not None else None,
                notes=(
                    *merit.notes,
                    prose.text(N_("trajet de cet appui et réapprovisionnement non chiffrés séparément")),
                ),
            )
    if (
        mining_configuration is not None
        and mining_configuration.fleet_ship is not None
        and mining_configuration.fleet_ship.equipment == "proposed"
        and merit.merits_per_hour is not None
    ):
        merit = replace(merit, confidence="C")
    if first is not None and first.get("laser_hotspot_status") == "unknown" and merit.merits_per_hour is not None:
        merit = replace(merit, confidence="C")
    candidate.merit_score = merit.as_dict()
    if method_unknown:
        candidate.merit_score["method_unknown"] = True
    candidate.merits_per_hour_est = merit.merits_per_hour
    candidate.score_confidence = merit.confidence
    share = usable[0].get("demand_share") if usable else None
    # la part de la soute que la station retenue absorbe, dite dans la table du score (18/09/2026 : « la capacité
    # de soute doit être prise en compte ») ; et ce que paie une tonne de la vente retenue, pénalités comprises,
    # pour la colonne Mérites/t des candidats (même valeur que la ligne retenue de la fiche)
    candidate.merit_score["demand_share"] = None if share is None else round(float(share), 3)
    candidate.merit_score["demand"] = usable[0].get("demand") if usable else None
    candidate.merit_score["capacity"] = capacity
    per_ton = usable[0].get("merits_per_ton") if usable else None
    scale = merit.penalty.value if merit.penalty.value is not None else 1.0
    # où aller : après le score, pour dire les mérites par tonne des autres anneaux pénalités du système comprises
    if usable and candidate.site_kind == "ring" and usable[0].get("site"):
        if prose.is_structured():
            candidate.evidence["site_display"] = {"kind": "ring", "site": usable[0]["site"]}
        candidate.evidence["drop_advice"] = _drop_advice(
            usable[0], ring_options, ring_details, sites, mining_name, rules, scale
        )
    candidate.evidence["best_merits_per_ton"] = (
        None if per_ton is None or candidate.status == "exclu" else round(float(per_ton) * scale, 1)
    )
    if share is not None and share < 1.0 and candidate.merits_per_hour_est is not None:
        candidate.merits_per_hour_est = round(candidate.merits_per_hour_est * share, 1)
        candidate.merit_score["merits_per_hour"] = candidate.merits_per_hour_est
    if first is not None and merit.ground_placement:
        placement = _placement_at_sale(
            merit.ground_placement,
            first,
            route_known=candidate.merits_per_hour_est is not None and (source is None or final_loop_factor is not None),
        )
        candidate.merit_score["ground_placement"] = placement
        first["ground_placement"] = placement.copy()
    share = merit.loop_share
    # A local outfit may have a usable extraction rate before its trip has
    # been measured. Only an actual zero-duration trip establishes a 100% share.
    if (
        share is None
        and (source is not None or selected_mining_context is None)
        and not (separate_method_rate or method_unknown)
    ):
        share = 1.0
    candidate.merit_score["loop_share"] = share
    selected_ratio, ratio_samples = calibration.basket_reference(candidate.best_method)
    candidate.evidence["mining_basket_receipt"] = _final_basket_receipt(
        valuation_receipts[-1] if valuation_receipts else "unavailable",
        basket_receipts[0] if basket_receipts else None,
        usable[0] if usable else None,
        [*options, *coproducts] if coproducts else options,
        source,
        candidate.merit_score,
        source_address=mining_address,
        summary_scope=mining_summary_scope,
        final_loop=final_loop_factor,
        final_loop_context=final_loop_context,
        ratio_proof={
            "value": selected_ratio,
            "samples": ratio_samples,
            "minimum": rules.score.min_samples,
        },
    )
    if basket is None and basket_receipts and isinstance(basket_receipts[0].get("rows"), list):
        candidate.evidence["unvalued_mining_history"] = _bounded_basket_receipt(
            {
                **basket_receipts[0],
                "branch": "historical",
                "state": "unlinked",
                "source_address": mining_address,
                "summary_scope": mining_summary_scope,
            }
        )
    if candidate.evidence["mining_basket_receipt"].get("reason") == "details_missing":
        note = prose.text(N_("Certains détails du calcul sont indisponibles."))
        merit = replace(merit, confidence="C", notes=(*merit.notes, note))
        candidate.score_confidence = "C"
        candidate.merit_score["confidence"] = "C"
        candidate.merit_score["notes"] = [*candidate.merit_score.get("notes", []), note]
    if loop_note_receipts:
        candidate.evidence["mining_basket_receipt"]["loop_note"] = {
            "index": loop_note_receipts[-1],
            "count": len(candidate.merit_score.get("notes") or []),
        }
    candidate.evidence["mining_basket_receipt"]["notes_guard"] = {
        "sale_claim_absent": True,
        "count": len(candidate.merit_score.get("notes") or []),
    }
    received = candidate.evidence["mining_basket_receipt"]
    bounded = _bounded_basket_receipt(received)
    if bounded.get("reason") == "receipt_limit" and received.get("reason") == "details_missing":
        bounded = {
            key: received.get(key)
            for key in (
                "version",
                "branch",
                "state",
                "reason",
                "score_merits_per_ton",
                "score_merits_per_hour",
                "loop_note",
                "notes_guard",
            )
        }
    candidate.evidence["mining_basket_receipt"] = bounded

    if "planetary" in methods and (
        candidate.evidence.get("ground_routes")
        or (
            source is None
            and any(body.get("refined") or body.get("noted") or body.get("rigs_by_commodity") for body in bodies)
        )
    ):
        if (
            candidate.status == "exclu"
            or MINING_ACTIVITY in activity_blocks(candidate, rules)
            or MINING_ACTIVITY in followed_avoided(candidate, rules)
            or not _mining_receipt_admits_decision(candidate.evidence, candidate.merits_per_hour_est)
        ):
            candidate.evidence.pop("ground_routes", None)
        elif source is None and candidate.pp_activity != "acquisition":
            documented = [sale for sale in comparable_sales if _ground(sale) and ground_seen(sale)]
            routes = {}
            for sale in _local_sale_contenders(documented):
                if sale is first:
                    hourly = candidate.merits_per_hour_est
                    placement = candidate.merit_score.get("ground_placement")
                    confidence = candidate.score_confidence
                else:
                    estimate = local_score(sale)
                    hourly = _hourly_at_demand(estimate.merits_per_hour, sale)
                    placement = _placement_at_sale(estimate.ground_placement, sale)
                    confidence = estimate.confidence
                key = sale["site"], sale["commodity"]
                previous = routes.get(key)
                if sale.get("merits_per_ton") is not None and (
                    previous is None
                    or hourly is not None
                    and (previous["merits_per_hour"] is None or hourly > previous["merits_per_hour"])
                ):
                    routes[key] = _ground_route(sale, hourly, confidence, placement)
            if routes:
                candidate.evidence["ground_routes"] = list(routes.values())
        routes = candidate.evidence.get("ground_routes")
        if (
            routes
            and mining_configuration is None
            and role_contexts
            and (ground_role := role_contexts.get("planetary_mining"))
        ):
            description = _ship_description(ground_role, ship_labels)
            route_ship = {
                key: description[key] for key in ("name", "model", "ident", "ship_key") if description.get(key)
            }
            if route_ship:
                for route in routes:
                    route["ship"] = route_ship.copy()

    yield candidate, source.distance_ly if source is not None else 0.0
    _detach_option_roles(candidate.evidence["rejected"])
    _detach_option_roles(candidate.alternatives)

    def alternative_hourly(option: dict[str, Any]) -> float | None:
        if source is None:
            estimate = local_score(option)
            if estimate.ground_placement:
                option["ground_placement"] = _placement_at_sale(estimate.ground_placement, option)
            return _hourly_at_demand(estimate.merits_per_hour, option)
        if not _mining_receipt_admits_decision(candidate.evidence, candidate.merits_per_hour_est):
            return None
        planetary = _ground(option)
        role = role_contexts.get("planetary_mining" if planetary else "ring_mining") if role_contexts else None
        # Start from the support's whole history, before the winning sale narrowed its sessions.
        original = _source_evidence(conn, source.distance_ly, source.place, rules, squadron, loop_context.memo)
        _, sale, _ = _score_support(
            conn, candidate, original, option, [option], sale_pools[planetary], target_place,
            ship_role_reader.effective_capacity(role) if role is not None else capacity,
            calibration, rules, squadron, loop_context, mining_ship, effect, source.distance_ly,
            rules.score.acquisition_estimate_margin, role_context=role, show_placement=True,
        )  # fmt: skip
        if sale.get("ground_placement"):
            option["ground_placement"] = sale["ground_placement"]
        return sale["merits_per_hour"]

    mining_blocker = activity_blocks(candidate, rules).get(MINING_ACTIVITY)
    _score_options(
        candidate,
        first,
        options,
        ring_options,
        alternative_hourly,
        target_refused=mining_blocker is not None and mining_blocker[0] == MINING_TARGET_BLOCK,
    )

    # en acquisition, le site est dans l'appui (son anneau est dit plus haut) : le RES d'ici reste celui de la chasse
    if source is None:
        # site et RES : le RES n'est qu'un bonus de fragments, il ne tient jamais le statut ; ce qui compte est
        # l'anneau visé (hotspot ou mesure) et ce que l'on sait du RES de cet anneau (drop, note, liste)
        planetary_focus = candidate.site_kind == "body" or (
            candidate.best_commodity is None and not (methods & set(ASTEROID_METHODS))
        )
        target = usable[0].get("site") if usable and candidate.site_kind == "ring" else None
        target_key = ring_key(target, name) if target else None
        target_site = (
            next((s for s in sites if ring_key(s.get("ring"), name) == target_key), None) if target_key else None
        )
        target_short = (body_short(target, name) or target) if target else None
        if planetary_focus:
            candidate.add_reason(prose.text(N_("site au sol : RES et anneaux sans objet")))
        elif target_site is not None and target_site.get("no_res"):
            noted = [s for s in target_site["sources"] if s.get("kind") == "note"]
            when = fmt_day(noted[-1].get("at")) if noted else "?"
            candidate.add_reason(
                prose.text(
                    N_(
                        "{0} sans RES d'après ta note du {1} : le hotspot suffit, un RES ne "
                        "serait qu'un bonus de fragments"
                    ),
                    _rank_native(target_short, ""),
                    _rank_native(when, ""),
                )
            )
            candidate.res_level, candidate.res_source = None, "note"
            candidate.res_seen_at = noted[-1].get("at") if noted else None
        elif target_site is not None and any(s.get("kind") in ("drop", "note") for s in target_site["sources"]):
            proof = [s for s in target_site["sources"] if s.get("kind") in ("drop", "note")][-1]
            how = (
                prose.text(N_("ton drop du {0}"), _rank_native(fmt_day(proof.get("at")), ""))
                if proof["kind"] == "drop"
                else prose.text(N_("ta note du {0}"), _rank_native(fmt_day(proof.get("at")), ""))
            )
            level = target_site.get("res_class")
            candidate.add_check(
                prose.text(
                    N_("{0} sur {1} confirmé par {2}"),
                    _rank_native(res_text(level), ""),
                    _rank_native(target_short, ""),
                    _rank_native(how, ""),
                ),
                verified=True,
            )
            candidate.res_level, candidate.res_source, candidate.res_seen_at = level, proof["kind"], proof.get("at")
        elif target_site is not None and target_site.get("res_class"):
            listed = sorted(
                {str(s["source"]) for s in target_site["sources"] if s.get("kind") == "catalog" and s.get("source")}
            )
            level = target_site["res_class"]
            candidate.add_reason(
                prose.text(
                    N_("{0} listé sur {1} ({2}), pas encore droppé : bonus de fragments à confirmer, sans bloquer"),
                    _rank_native(res_text(level), ""),
                    _rank_native(target_short, ""),
                    _rank_native(_joined(", ", listed) or "liste", ""),
                )
            )
            candidate.res_level, candidate.res_seen_at = level, None
            candidate.res_source = listed[0] if listed else candidate.res_source
        elif res_level is None:
            if usable and usable[0].get("hotspot"):
                candidate.add_reason(
                    prose.text(
                        N_("RES non observé : le hotspot désigne l'anneau, un RES ne serait qu'un bonus de fragments")
                    )
                )
            else:
                candidate.add_reason(
                    prose.text(N_("RES non observé : aucun bonus de fragments connu ici, le minage reste possible"))
                )
        else:
            elsewhere = [
                s
                for s in sites
                if s.get("res_class") and (target_key is None or ring_key(s.get("ring"), name) != target_key)
            ]
            if elsewhere:
                where = _joined(
                    ", ",
                    (
                        prose.text(
                            N_("{0} sur {1}"),
                            _rank_native(prose.term("site", s["res_class"], short=True), ""),
                            _rank_native(body_short(s["ring"], name) or s["ring"], ""),
                        )
                        for s in elsewhere[:3]
                    ),
                )
                text = prose.add(
                    prose.text(N_("RES {0}"), _rank_native(where, "")),
                    prose.text(N_(" : pas sur {0}"), _rank_native(target_short, "")) if target_short else "",
                )
            else:
                text = prose.text(
                    N_(
                        "{0} vu ({1}, {2}), anneau inconnu : à repérer dans la carte du "
                        "système, ou à noter dans l'écran Ici"
                    ),
                    _rank_native(res_text(res_level), ""),
                    _rank_native(_source_label(res_source), ""),
                    _rank_native(fmt_day(res_seen_at), ""),
                )
            candidate.add_reason(prose.add(text, prose.text(N_(" ; bonus de fragments seulement"))))
        # un RES plus fort sur un autre anneau que celui visé : dit, pour ne pas y aller par erreur
        if target_site is not None and not planetary_focus and candidate.best_commodity:
            stronger = [
                s
                for s in sites
                if s.get("res_class")
                and ring_key(s.get("ring"), name) != target_key
                and RES_RANK.get(s["res_class"], -1) > RES_RANK.get(candidate.res_level or "", -1)
            ]
            if stronger:
                candidate.add_reason(
                    prose.add(
                        prose.add(
                            "RES ",
                            _joined(
                                ", ",
                                (
                                    prose.text(
                                        N_("{0} sur {1} ({2})"),
                                        _rank_native(prose.term("site", s["res_class"], short=True), ""),
                                        _rank_native(body_short(s["ring"], name) or s["ring"], ""),
                                        _rank_native(ring_class_text(s.get("class")), ""),
                                    )
                                    for s in stronger[:2]
                                ),
                            ),
                        ),
                        prose.text(
                            N_(" : pas pour {0}"), _rank_native(prose.term("commodity", candidate.best_commodity), "")
                        ),
                    )
                )
    if mining_blocker is not None:
        # le minage ne paie rien ici (carrier forteresse, acquisition) : rien à vérifier sur place pour lui, ses
        # points de marché, de site et de teneur ne tiennent plus le statut du système
        del candidate.checklist[mining_checks:]
        del candidate.check_points[mining_checks:]
    # les points du minage (site, marché, teneur, mérites du renforcement) : ils ne tiennent le statut que si le minage
    # est coché ; un reclassement selon les cases les rend ou les retire (`checklist_for`, `rerank`)
    candidate.check_points[mining_checks:] = [
        replace(point, mining=True) for point in candidate.check_points[mining_checks:]
    ]
    yield _finish_activities(
        candidate,
        system,
        stations,
        settings,
        rules,
        activities,
        calibration,
        context,
        effect,
        base,
        carriers,
        carrier_check,
        loop_context,
        role_loops,
        role_contexts,
        cargo_configurations,
        ship_labels,
        activity_target_rules,
        merit=merit,
        selected_mining_context=selected_mining_context,
        station_free_rule=station_free_rule,
        station_free_excluded=station_free_excluded,
        no_sale_station=no_sale_station,
        stationless=stationless,
    )


def _finish_activities(
    candidate,
    system,
    stations,
    settings,
    rules,
    activities,
    calibration,
    context,
    effect,
    base,
    carriers,
    carrier_check,
    loop_context,
    role_loops,
    role_contexts,
    cargo_configurations,
    ship_labels,
    activity_target_rules,
    *,
    merit=None,
    selected_mining_context=None,
    station_free_rule=None,
    station_free_excluded=False,
    no_sale_station=None,
    stationless=(),
):
    """Apply the same carrier, location and hourly-rate checks with or without a mining plan."""
    address = candidate.system_address
    if (
        candidate.carrier_status == "inconnu"
        and rules.carrier_only_in_stronghold
        and candidate.powerplay_state not in (None, "Stronghold")
    ):
        candidate.carrier_status = "sans objet"
    if candidate.carrier_status == "inconnu" and candidate.powerplay_state is None:
        # l'état Powerplay manque : la question du carrier ne se pose pas encore, et sa ligne ne fait
        # que doubler « état Powerplay » dans la liste
        candidate.carrier_status = "sans objet"
    if candidate.carrier_status == "inconnu" and candidate.pp_activity in ("reinforcement", "acquisition"):
        # le carrier d'un de tes Strongholds est le tien : il ne gêne que la sape, la vérification est sans objet
        candidate.carrier_status = "sans objet"
    if candidate.carrier_status == "inconnu":
        here = None
        if system is not None and system["x"] is not None:
            here = (float(system["x"]), float(system["y"]), float(system["z"]))
        spacing = _carrier_spacing(here, candidate.controlling_power, carriers, rules)
        if spacing is not None:
            candidate.evidence["carrier_spacing_ly"] = round(spacing, 1)
            candidate.add_reason(
                prose.text(
                    N_("{0} improbable : un autre de {1} à {2} AL, sous les {3} AL d'espacement habituel"),
                    _rank_native(carrier_word(), ""),
                    _rank_native(candidate.controlling_power, ""),
                    _rank_native(spacing, ".0f"),
                    _rank_native(rules.carrier_min_spacing_ly, ".0f"),
                )
            )
        if carrier_check is not None:
            candidate.add_check(
                prose.text(
                    N_("absence de {0} à revérifier (dernier honk le {1}, cycle {2})"),
                    _rank_native(carrier_word(), ""),
                    _rank_native(fmt_day(carrier_check["verified_at"]), ""),
                    _rank_native(carrier_check["cycle_id"], ""),
                ),
                label=prose.text(N_("absence de {0} à revérifier"), _rank_native(carrier_word(), "")),
                detail=prose.text(
                    N_("dernier honk le {0}, cycle {1}"),
                    _rank_native(fmt_day(carrier_check["verified_at"]), ""),
                    _rank_native(carrier_check["cycle_id"], ""),
                ),
                kind="carrier",
            )
        else:
            candidate.add_check(
                prose.text(N_("absence de {0} (scan FSS sur place)"), _rank_native(carrier_word(), "")),
                label=prose.text(N_("absence de {0}"), _rank_native(carrier_word(), "")),
                detail=prose.text(N_("scan FSS sur place")),
                kind="carrier",
            )

    # les pénalités du système, celles du minage : elles pèsent sur toute la déstabilisation, livraisons et marché
    # inondé compris (D239)
    loop_penalty = scoring.penalty_factor(context, calibration, rules, base) if candidate.penalties_apply else None
    if merit is None and loop_penalty is not None:
        candidate.merit_score = {"penalty": loop_penalty.as_dict()}
    target = _loop_target(
        candidate,
        system,
        settings,
        rules,
        effect.merits,
        loop_penalty,
        scoring.penalty_known(loop_penalty, context) if loop_penalty is not None else True,
    )
    flood_loop = None
    cargo_lines = None
    cargo_winners = {}
    if merit is None and activities.isdisjoint((power_loops.TRANSPORT, power_loops.FLOOD)):
        loop = None
    elif cargo_configurations is not None:
        loop = None
        cargo_lines, cargo_winners = _cargo_comparison(
            cargo_configurations, candidate, target, stations, rules, calibration
        )
    elif role_loops and {"power_transport", "flood"} <= role_loops.keys():
        transport_context, flood_context = role_loops["power_transport"], role_loops["flood"]

        def role_target(loop_role: power_loops.LoopContext) -> power_loops.Target:
            return replace(
                target,
                station=loop_role.required_pad in PAD_RANK
                and power_loops.has_station(
                    [dict(station) for station in stations],
                    loop_role.required_pad,
                    DAMAGED_STATION_STATES,
                ),
            )

        loop = (transport_context, role_target(transport_context))
        flood_loop = (flood_context, role_target(flood_context))
    else:
        loop = (loop_context, target)
    # le classement des activités vient en dernier : le score du minage y est complet (part de soute comprise) et
    # le RES du système est résolu, ce dont dépend la chasse aux primes
    _rank_activities(
        candidate,
        rules,
        calibration,
        address=address,
        activities=activities,
        mining=merit,
        loop=loop,
        merit_bonus=effect.merits,
        in_conflict=target.in_conflict,
        flood_loop=flood_loop,
        cargo_lines=cargo_lines,
    )
    if activity_target_rules is not None:
        # Fleet comparison varies the station-access flag alone. Single-role
        # rotations may instead have distinct transport and flood targets.
        activity_target_rules.update(
            applied_rules.for_scores(
                rules,
                candidate.activity_scores,
                target,
                transport_target=loop[1] if loop is not None else target,
                flood_target=flood_loop[1] if flood_loop is not None else target,
            )
        )
    if role_contexts or cargo_configurations is not None:
        activity_ships = {}
        for item in candidate.activity_scores:
            key = item.get("key")
            if key in cargo_winners:
                owner, winning_estimate = cargo_winners[key]
                for option in candidate.evidence.get("cargo_ship_options", ()):
                    estimate = option["activities"].get(key)
                    if estimate is not None and item.get("blocked"):
                        option["activities"][key] = {"reason": item["blocked"]}
                    elif estimate is not None and item.get("avoided"):
                        estimate["avoided"] = item["avoided"]
                if item.get("merits_per_hour") is not None and not item.get("blocked"):
                    if not item.get("avoided"):
                        winning_estimate["selected"] = True
                    if owner.ship:
                        activity_ships[key] = owner.ship
                    if owner.loop.role_context:
                        item["role_context"] = _role_metadata(owner.loop.role_context)
                continue
            chosen_context = (
                selected_mining_context
                if key == "sell_mined_resources"
                else role_contexts.get("flood" if key == power_loops.FLOOD else "power_transport")
                if key in (power_loops.TRANSPORT, power_loops.FLOOD, power_loops.COMBINED)
                else None
            )
            if chosen_context is not None:
                item["role_context"] = _role_metadata(chosen_context)
                ship_detail = _ship_description(chosen_context, ship_labels)
                if ship_detail["ship_key"] is not None or ship_detail["equipment"] == "custom":
                    activity_ships[key] = ship_detail
        candidate.evidence["activity_ships"] = activity_ships
        candidate.evidence["best_ship_sort"] = _ship_sort_value(activity_ships.get(candidate.best_activity))
    if station_free_rule is not None:
        cause, unconditional, judged = station_free_rule
        pays_here = [
            str(score["key"])
            for score in candidate.activity_scores or []
            if score.get("key") in judged and score.get("merits_per_hour") is not None and not score.get("blocked")
        ]
        candidate.evidence["station_free"] = {
            "cause": cause,
            "keep_with": sorted({*unconditional, *pays_here}),
            "excluded": station_free_excluded,
        }
    if no_sale_station is not None:
        paying = [
            str(score.get("label") or score.get("key"))
            for score in candidate.activity_scores or []
            if score.get("key") in stationless and score.get("merits_per_hour") is not None and not score.get("blocked")
        ]
        if paying:
            candidate.add_reason(
                prose.text(
                    N_("{0} : rien à vendre ici, mais {1} ne demande aucune station"),
                    _rank_native(no_sale_station, ""),
                    _rank_native(_joined(", ", paying), ""),
                )
            )
        else:
            candidate.evidence["station_free"]["excluded"] = "exclusion" not in candidate.evidence
            _exclude(candidate, no_sale_station)
            candidate.evidence["best_merits_per_ton"] = None
    candidate.evidence["checklist_all"] = list(candidate.checklist)
    candidate.evidence["checklist_mining"] = [point.text for point in candidate.check_points if point.mining]
    candidate.evidence["check_points_all"] = [point.as_dict() for point in candidate.check_points]
    candidate.check_points = check_points_for(candidate.evidence, activities) or []
    candidate.checklist = checklist_for(candidate.evidence, activities) or []
    if candidate.status != "exclu":
        candidate.status = _status_for_checks(candidate.checklist)
    elif "exclusion" in candidate.evidence:
        candidate.evidence.pop("cargo_ship_options", None)
    return candidate


def checklist_for(evidence: Mapping[str, Any], activities: Iterable[str]) -> list[str] | None:
    """Les points à confirmer sur place qui tiennent le statut avec ces cases : tous, minage coché ; sans ceux du
    minage sinon (un joueur qui ne mine pas n'a rien à prospecter : relecture de l'écran Ici, 28/09/2026). None pour une
    ligne d'avant ce partage, que rien ne permet de refaire sans la réévaluer."""
    points = check_points_for(evidence, activities)
    if points is not None:
        return [point.text for point in points]
    everything = evidence.get("checklist_all")
    if not isinstance(everything, list):
        return None
    return [str(item) for item in everything]


def check_points_for(evidence: Mapping[str, Any], activities: Iterable[str]) -> list[checks.Point] | None:
    """Choose checks by activity keys; old rows require a full evaluation before changing their scope."""
    everything = evidence.get("check_points_all")
    if not isinstance(everything, list):
        return None
    mining = MINING_ACTIVITY in set(activities)
    points = [checks.Point.from_dict(item) for item in everything]
    return [point for point in points if mining or not point.mining]


def evaluate_one(
    conn: sqlite3.Connection,
    address: int,
    name: str | None,
    settings: Settings,
    rules: GameRules,
    *,
    now: datetime | None = None,
    commodities: frozenset[str] | None = None,
    methods: frozenset[str] | None = None,
    reference_system: str | None = None,
    activities: frozenset[str] | None = None,
    selection: market_selection.Snapshot | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    activity_target_rules: dict[str, tuple[applied_rules.ActivityTargetRule, ...]] | None = None,
) -> Candidate:
    """Évalue un seul système avec la même logique que la table ; `reference_system` (lieu de départ des
    distances) remplace celui du profil."""
    moment = now or datetime.now(UTC)
    role_snapshot = (
        role_snapshot
        if role_snapshot is not None
        else ship_role_reader.load(conn, settings, rules, moment, methods=methods)
    )
    role_contexts = _calculation_contexts(role_snapshot)
    reference = _reference_position(conn, reference_system or settings.reference_system)
    plans = _mining_configurations(conn, rules, role_snapshot, settings.power, methods)
    calibration = (
        None
        if plans
        else scoring.calibrate(
            conn,
            rules,
            power=settings.power,
            mining_context=role_contexts.get("ring_mining"),
            include_market_facts=False,
        )
    )
    return evaluate_system(
        conn,
        address,
        name,
        settings,
        rules,
        moment,
        reference,
        commodities,
        methods=methods,
        calibration=calibration,
        carriers=repo.stronghold_carrier_positions(conn),
        means=price_means(conn, rules),
        squadron=repo.squadron_state(conn),
        activities=activities if activities is not None else repo.chosen_activities(conn, DEFAULT_ACTIVITIES),
        followed_faction=followed_faction(conn),
        selection=selection,
        role_snapshot=role_snapshot,
        fleet_configurations=plans,
        activity_target_rules=activity_target_rules,
    )


def followed_faction(conn: sqlite3.Connection) -> str | None:
    """La faction suivie, comme l'écran Stratégie la lit (celle qu'il a choisie, sinon celle de l'escadron), sous son
    nom exact quand il est connu localement, sinon tel que saisi ; None sans faction."""
    from emerit.strategy import followed_faction as strategy_faction  # import local : Stratégie importe ce module

    typed, resolved = strategy_faction(conn)
    return resolved or typed or None


def generate(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    *,
    now: datetime | None = None,
    commodities: frozenset[str] | None = None,
    methods: frozenset[str] | None = None,
    pace: Callable[[], None] | None = None,
    reference_system: str | None = None,
    terms_lang: str | None = None,
    selection: market_selection.Snapshot | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    _stream_sink: Callable[[Candidate], None] | None = None,
    _local_scope: local_ranking_scope.Scope | None = None,
    _local_selection: Callable[[local_ranking_scope.Selection], None] | None = None,
) -> list[Candidate]:
    """Évalue tout l'univers ; `pace`, s'il est donné, est appelé tous les PACE_EVERY systèmes pour rendre la
    main (l'évaluation est un long calcul Python, l'interface partage l'interpréteur avec lui).

    La prose rangée avec la table (raisons, vérifications, détail des scores) se compose tout entière dans les termes
    du jeu `terms_lang` (None : ceux actifs au début du calcul), posés pour ce fil seulement (`terms.using`) : un
    changement de réglage pendant le calcul ne mêle pas deux clients dans une même table. L'appelant range cette
    langue dans les paramètres du classement (`TERMS_PARAMETER`)."""
    with terms.using(terms_lang or terms.current()):
        return _generate(
            conn,
            settings,
            rules,
            now=now,
            commodities=commodities,
            methods=methods,
            pace=pace,
            reference_system=reference_system,
            selection=selection,
            role_snapshot=role_snapshot,
            stream_sink=_stream_sink,
            local_scope=_local_scope,
            local_selection=_local_selection,
        )


def _focus_deadlines(focus: Mapping[tuple[int, str], bool], rules: FocusRules, moment: datetime) -> dict[int, float]:
    """First change in the effective daily bonus for each system with a recorded present or future focus."""
    today = rules.day(moment)
    positive = defaultdict(set)
    for (address, day), focused in focus.items():
        if focused and day >= today:
            try:
                parsed = date.fromisoformat(day)
            except ValueError:
                continue
            if parsed.isoformat() == day:  # Only the exact day keys used by evaluate_system can match.
                positive[address].add(parsed)
    deadlines = {}
    current = date.fromisoformat(today)
    for address, days in positive.items():
        boundary = min(days)
        if current == boundary:
            while boundary in days and boundary < date.max:
                boundary += timedelta(days=1)
            if boundary in days:
                continue
        deadlines[address] = rules.day_start(boundary.isoformat()).timestamp()
    return deadlines


def _generate(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    *,
    now: datetime | None,
    commodities: frozenset[str] | None,
    methods: frozenset[str] | None,
    pace: Callable[[], None] | None,
    reference_system: str | None,
    selection: market_selection.Snapshot | None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    stream_sink: Callable[[Candidate], None] | None = None,
    local_scope: local_ranking_scope.Scope | None = None,
    local_selection: Callable[[local_ranking_scope.Selection], None] | None = None,
) -> list[Candidate]:
    moment = now or datetime.now(UTC)
    chosen = repo.chosen_activities(conn, DEFAULT_ACTIVITIES)
    mining = MINING_ACTIVITY in chosen
    fleet_required = requires_fleet(chosen)
    if role_snapshot is None:
        role_snapshot = (
            ship_role_reader.load(conn, settings, rules, moment, methods=methods)
            if fleet_required
            else ship_role_reader.UNUSED
        )
    role_contexts = _calculation_contexts(role_snapshot)
    plans = _mining_configurations(conn, rules, role_snapshot, settings.power, methods) if mining else ()
    fleet_roles = tuple(plan.context for plan in plans)
    effective_methods = ranking_mining_methods(
        role_snapshot, role_contexts, rules, methods, settings.mining_methods, fleet_roles
    )
    selection = selection if selection is not None else market_selection.load(conn)
    reference = _reference_position(conn, reference_system or settings.reference_system)
    goals = active_goals(conn, moment) if mining else {}
    calibration = (
        plans[0].calibration
        if plans
        else scoring.calibrate(
            conn,
            rules,
            power=settings.power,
            mining_context=role_contexts.get("ring_mining") if mining else None,
            include_market_facts=False,
        )
    )
    territory = repo.power_territory(conn, settings.power)
    penalties = repo.all_system_penalties(conn)
    focus = repo.all_system_focus(
        conn, power=settings.power or "", rules=rules.focus
    )  # tes relevés de ciblage, lus une fois pour toute la table
    carriers = repo.stronghold_carrier_positions(conn)  # règle d'espacement des carriers forteresses
    means = price_means(conn, rules) if mining else {}
    squadron = repo.squadron_state(conn)  # avantages d'escadron déclarés dans la fenêtre
    followed = followed_faction(conn)  # sa règle de juridiction écarte des activités (décision 6)
    readings = _penalty_readings(conn, penalties, territory, rules)
    ships = (
        role_snapshot.legacy_ships
        if role_snapshot.legacy_ships is not None
        else repo.Fleet()
        if role_contexts or not fleet_required
        else repo.fleet(conn)
    )
    # départs des boucles de puissance et leurs marchés : lus une fois, chaque départ n'est interrogé qu'une fois
    loop_context = (
        power_loops.LoopContext.load(
            conn,
            power=settings.power,
            required_pad=settings.required_pad,
            max_age_hours=settings.market_max_age_hours,
            now=moment,
            closed=DAMAGED_STATION_STATES,
            ships=ships,
            selection=selection,
        )
        if fleet_required
        else None
    )
    role_loops = (
        {key: loop_context.for_role(context) for key, context in role_contexts.items()}
        if role_contexts and loop_context
        else None
    )
    cargo_configurations = _cargo_configurations(role_snapshot, loop_context, role_loops) if loop_context else None
    role_fingerprint = ranking_role_fingerprint(role_snapshot)
    mines = (
        _universe(
            conn,
            effective_methods,
            settings,
            rules,
            (
                _calculation_pads(
                    role_contexts, (*fleet_roles, *role_snapshot.fleet_cargo), role_snapshot.fleet_assignments
                )
                or frozenset({"S"})
            )
            if role_contexts or plans or role_snapshot.fleet_assignments
            else None,
            laser_requirements=_laser_market_requirements(conn, role_snapshot, rules, settings, effective_methods),
            selection=selection,
            commodities=commodities,
            now=moment,
        )
        if mining
        else {}
    )
    universe = {**mines, **_activity_destinations(conn, settings, rules, chosen)}
    if (local_scope is None) != (local_selection is None):
        raise ValueError("Local ranking requires its scope and selection observer together")
    if local_scope is not None:
        if reference is None or tuple(reference) != tuple(local_scope.center):
            raise ValueError("Local ranking center does not match the evaluation reference")
        selected = local_ranking_scope.select(conn, universe, local_scope, max_systems=RANKING_MAX_ROWS)
        local_selection(selected)
        universe = selected.systems
    refresh = ranking_refresh.active.get() if stream_sink is not None and local_scope is None else None
    thresholds = (0, rules.state_prices.min_age_hours, settings.market_max_age_hours, settings.market_fresh_hours)
    if refresh is not None:
        focus_deadlines = _focus_deadlines(focus, rules.focus, moment)
        calibrations = tuple(plan.calibration for plan in plans) if plans else (calibration,)
        shared_inputs = (
            goals,
            carriers,
            followed,
            reference,
            territory,
            loop_context.own if loop_context else (),
            {addr: tuple(row) for addr, row in penalties.items()},
            readings,
            focus,
            squadron,
            chosen,
            *calibrations,
        )
        shared_origins = {place.address for place in loop_context.own} if loop_context else set()
        for cal in calibrations:
            for trip in (*cal.loops.loops, *cal.loops.trips):
                shared_origins.add(trip.origin)
        refresh.prepare(
            conn,
            shared_inputs,
            shared_origins,
            means,
            universe,
        )
    candidates: list[Candidate] = []
    for index, (address, name) in enumerate(universe.items(), start=1):
        if (
            refresh is not None
            and (received := refresh.receive(conn, address, name, mining_candidate=address in mines)) is not None
        ):
            stream_sink(received)
            if pace is not None and index % PACE_EVERY == 0:
                pace()
            continue
        validity = ranking_refresh.Validity(moment, thresholds) if refresh is not None else None
        if validity is not None:
            validity.until = focus_deadlines.get(address, math.inf)
        mark = ranking_refresh.observing.set(validity)
        try:
            candidate = evaluate_system(
                conn,
                address,
                name,
                settings,
                rules,
                moment,
                reference,
                commodities,
                goals,
                methods=methods,
                calibration=calibration,
                territory=territory,
                penalties=penalties,
                penalty_readings=readings,
                focus=focus,
                carriers=carriers,
                means=means,
                squadron=squadron,
                activities=chosen,
                followed_faction=followed,
                loop_context=loop_context,
                fleet=ships,
                selection=selection,
                role_snapshot=role_snapshot,
                role_loops=role_loops,
                fleet_configurations=plans,
                cargo_configurations=cargo_configurations,
                role_fingerprint=role_fingerprint,
                mining_candidate=address in mines,
            )
            if stream_sink is None:
                candidates.append(candidate)
            else:
                stream_sink(candidate)
        finally:
            ranking_refresh.observing.reset(mark)
        if pace is not None and index % PACE_EVERY == 0:
            pace()
    # rang : statut, puis mérites par heure théoriques quand un score existe, puis prix retenu
    candidates.sort(key=_candidate_rank_key)
    return candidates


def _candidate_rank_key(c: Candidate) -> tuple[Any, ...]:
    """Keep the historical stable Python ordering for both transports."""
    return (
        STATUS_ORDER.get(c.status, 9),
        -(c.merits_per_hour_est if c.merits_per_hour_est is not None else -1.0),
        -c.score,
        -float(((c.evidence.get("hotspot_best") or {}).get("price")) or 0),
        -RES_RANK.get(c.res_level or "", -1),
        c.distance_ly if c.distance_ly is not None else math.inf,
        c.system_name,
    )


NO_ACTIVITY_REASON = N_("aucune activité cochée ne paie de mérites ici")
MINING_UNAVAILABLE_REASON = N_("estimation du minage indisponible")


def _stored_no_activity(conn: sqlite3.Connection, run_id: int, *, message: str = NO_ACTIVITY_REASON) -> str:
    """Render the new rerank leaf from truthful existing provenance, without repair."""
    from emerit import i18n

    row = conn.execute("SELECT parameters FROM candidate_runs WHERE run_id = ?", (run_id,)).fetchone()
    parameters = json.loads(row[0]) if row is not None else {}
    language = parameters.get(prose.PROSE_LANGUAGE_PARAMETER)
    code = parameters.get(TERMS_PARAMETER)
    version = parameters.get(prose.PROSE_VERSION_PARAMETER)
    if (
        type(language) is not str
        or language not in terms.LANGS
        or type(code) is not str
        or code not in terms.LANGS
        or type(version) is not int
        or version != prose.PROSE_VERSION
    ):
        raise ValueError("Ranking prose provenance is incompatible")
    context = prose.RankProseContext(i18n.lang(language), code, version)
    return prose.render(Msg(message), context)


def rerank_messages(conn: sqlite3.Connection, run_id: int, activities: frozenset[str]) -> int:
    """Reorder compatible stored projections through the native public hook once."""
    with prose.structured():
        return rerank(conn, run_id, activities)


# marqueur des exécutions dont chaque ligne porte TOUTES les activités chiffrées : celles-là se reclassent
# sans réévaluation quand tu coches ou décoches une case
ALL_ACTIVITIES_KEY = "all_activities"


def rerank(conn: sqlite3.Connection, run_id: int, activities: frozenset[str]) -> int:
    """Reclasse une table déjà calculée selon les activités cochées, sans rien réévaluer.

    Chaque ligne porte déjà ce que vaut CHAQUE activité ici : cocher une case ne change que le choix de la
    meilleure et l'ordre des lignes. Une réévaluation complète de l'univers demande une minute et demie sur une
    base réelle, ce reclassement une seconde (relevé par l'utilisateur le 22 septembre 2026, qui voyait la table
    ne bouger qu'au bout d'une ou deux minutes)."""
    no_activity = _stored_no_activity(conn, run_id) if prose.is_structured() else NO_ACTIVITY_REASON
    unavailable = (
        _stored_no_activity(conn, run_id, message=MINING_UNAVAILABLE_REASON)
        if prose.is_structured()
        else MINING_UNAVAILABLE_REASON
    )
    chosen = json.dumps(sorted(activities), ensure_ascii=False)
    ranked: list[tuple[tuple[Any, ...], tuple[Any, ...]]] = []
    for row in repo.candidates_to_rerank(conn, run_id):
        scores = json.loads(row["activity_scores"] or "[]") or []
        best = choose_activity(scores, activities)
        status = str(row["status"])
        stored = json.loads(row["checklist"] or "[]") or []
        split = {
            "checklist_all": json.loads(row["checklist_all"]) if row["checklist_all"] else None,
            "checklist_mining": json.loads(row["checklist_mining"]) if row["checklist_mining"] else [],
            "check_points_all": json.loads(row["check_points_all"]) if row["check_points_all"] else None,
        }
        points = check_points_for(split, activities)
        checklist = checklist_for(split, activities)
        reason_points = json.loads(row["reason_points"]) if row["reason_points"] else None
        reason_kinds = {point.get("kind") for point in reason_points or ()}
        choice_excluded = (
            not reason_kinds.isdisjoint(_MINING_CHOICE_EXCLUSIONS.values()) and "exclusion" not in reason_kinds
        )
        resolve_status = (checklist is not None and status != "exclu") or choice_excluded
        if checklist is None:
            checklist = stored  # une table d'avant le partage des points : ils restent tels quels
        if resolve_status:
            status = _status_for_checks(checklist)
        merits = best.get("merits_per_hour") if best else None
        if reason_points is not None:
            reason_points = [point for point in reason_points if point.get("kind") not in _CHOICE_REASONS]
            reasons = [point["text"] for point in reason_points]
        else:
            reasons = json.loads(row["reasons"] or "[]") or []
        excluded = _mining_choice_exclusion(scores, activities) if best is None else None
        if excluded and status != "exclu" and reason_points is not None:
            status = "exclu"
            kind, reason = excluded
            reason_points.insert(0, {"text": reason, "kind": kind})
            reasons.insert(0, reason)
        elif best is None:
            mining_unavailable = any(
                _ticked(score, activities) and not mining_decision_available(score)
                for score in scores
                if isinstance(score, Mapping)
            )
            reason = unavailable if mining_unavailable else no_activity
            kind = "estimate_unavailable" if mining_unavailable else "no_activity"
            reasons.append(reason)
            if reason_points is not None:
                reason_points.append({"text": reason, "kind": kind})
        key = (
            STATUS_ORDER.get(status, 9),
            -(merits if merits is not None else -1.0),
            -float(row["score"] or 0.0),
            -float(row["hotspot_price"] or 0),
            -RES_RANK.get(str(row["res_level"] or ""), -1),
            float(row["distance_ly"]) if row["distance_ly"] is not None else math.inf,
            str(row["system_name"] or ""),
        )
        values = (
            str(best["key"]) if best else None,
            str(best["label"]) if best else None,
            merits,
            best.get("confidence") if best else None,
            chosen,
            json.dumps([point.as_dict() for point in points] if points is not None else None, ensure_ascii=False),
            json.dumps(reason_points, ensure_ascii=False),
            json.dumps(reasons, ensure_ascii=False),
            status,
            json.dumps(checklist, ensure_ascii=False),
            int(row["candidate_id"]),
        )
        ranked.append((key, values))
    ranked.sort(key=lambda item: item[0])
    repo.update_candidate_ranking(conn, [(rank, *values) for rank, (_key, values) in enumerate(ranked, start=1)])
    return len(ranked)


def station_free_flips(conn: sqlite3.Connection, run_id: int, activities: frozenset[str]) -> bool:
    """Ces cases changeraient-elles l'exclusion « aucune station » d'une ligne de la table ? Un système sans station
    vendable n'est gardé que pour une activité cochée qui s'en passe (les primes, les kills de vaisseaux de
    puissance) : un reclassement, qui ne réévalue rien, le laisserait écarté ou gardé à tort, et la table dirait autre
    chose que l'écran Ici. Vrai : il faut réévaluer (`AppEngine._rerank_candidates`)."""
    ticked = set(activities)
    for row in repo.station_free_rows(conn, run_id):
        try:
            rule = json.loads(row["station_free"])
        except (TypeError, ValueError):
            return True  # illisible : la réévaluation tranche
        if not isinstance(rule, dict) or not isinstance(rule.get("excluded"), bool):
            return True  # Older rows lack a reliable exclusion identity and must be evaluated again.
        keep = bool(ticked & {str(key) for key in rule.get("keep_with") or []})
        excluded_for_it = row["status"] == "exclu" and rule["excluded"]
        if (keep and excluded_for_it) or (not keep and row["status"] != "exclu"):
            return True
    return False


class CandidateSelectionChanged(RuntimeError):
    """A local calculation no longer belongs to the committed market selection."""


class RankingMarketChanged(CandidateSelectionChanged):
    """A newer committed market choice superseded the ranking snapshot."""


def ranking_market_selection(conn: sqlite3.Connection, expected_stamp: str | None = None) -> market_selection.Snapshot:
    """Read the current choice and distinguish a confirmed edit from an invalid receipt."""
    _, current = market_selection.load_strict(conn)
    if current is None:
        raise RankingDataRejected("Invalid ranking market selection")
    if expected_stamp is None or current.stamp == expected_stamp:
        return current
    captured_revision = market_selection.stamp_revision(expected_stamp)
    if captured_revision is not None and current.revision > captured_revision:
        raise RankingMarketChanged("Market selection changed before the ranking could be stored")
    raise RankingDataRejected("Inconsistent ranking market selection revision")


class RankingCapacityExceeded(RuntimeError):
    """Unchanged inputs cannot fit the bounded ranking; retrying cannot repair them."""

    def __init__(self, dimension: str, actual: int, maximum: int):
        self.dimension, self.actual, self.maximum = dimension, actual, maximum
        super().__init__(f"Ranking {dimension} exceeds its capacity ({actual} > {maximum})")


class RankingSpoolError(RuntimeError):
    """The temporary ranking transport is unavailable or no longer exact."""


class RankingDataRejected(RuntimeError):
    """Deterministic candidate data cannot be represented in the ranking."""


class RankingKeyRejected(RankingDataRejected):
    """A deterministic ranking key cannot be held in the bounded index."""


class _RankingSpool:
    """Repeatable canonical rows, owned by the surrounding temporary-file scope."""

    def __init__(self, stream, count: int, total: int, ship_catalogue=None):
        self.ship_catalogue = ship_catalogue
        self._stream, self._count, self._total = stream, count, total
        self._reading = False
        self._prepared_for = None

    def __len__(self) -> int:
        return self._count

    def __iter__(self):
        for row, _frame in self.checked_frames():
            yield row

    def checked_frames(self):
        with closing(self._checked_rows()) as checked:
            for row, frame, _evidence in checked:
                yield row, frame

    def uses_prefetch(self) -> bool:
        return self._total >= _RANKING_PREFETCH_MIN_BYTES and len(self) <= RANKING_MAX_ROWS

    def _checked_rows(self, *, captured_hashes: bytes | None = None):
        """Read evidence from the canonical bindings accepted at this rank."""
        with closing(_RankingSpool.frames(self)) as frames:
            for rank, frame in enumerate(frames, 1):
                try:
                    if type(frame) is not bytes:
                        raise ValueError("Ranking frame is not immutable")
                    decoded = json.loads(frame[8:])
                    if type(decoded) is not list:
                        raise ValueError("Ranking frame is not a list")
                    row = tuple(decoded)
                    if row[0] != rank:
                        raise ValueError("Ranking frame is out of order")
                    if repo.matches_candidate_frame(frame, rank, captured_hashes):
                        evidence = json.loads(row[-1])
                    else:
                        canonical, evidence = repo.checked_candidate_frame(row)
                        if canonical != frame:
                            raise ValueError("Ranking frame is not canonical")
                        del canonical
                except (ValueError, IndexError, TypeError, RecursionError, repo.CandidateWriteError) as exc:
                    raise RankingSpoolError("Ranking spool frame is invalid") from exc
                yield row, frame, evidence

    def batches(self):
        frames, size = [], 0
        for frame in self.frames():
            if frames and (len(frames) >= _RANKING_BATCH_ROWS or size + len(frame) > _RANKING_BATCH_BYTES):
                yield tuple(frames)
                frames, size = [], 0
            frames.append(frame)
            size += len(frame)
        if frames:
            yield tuple(frames)

    def frames(self):
        if self._reading:
            raise RankingSpoolError("Concurrent ranking spool reads are not supported")
        self._reading = True
        try:
            self._stream.seek(0)
            consumed = 0
            for _ in range(self._count):
                header = self._stream.read(8)
                if len(header) != 8:
                    raise RankingSpoolError("Ranking spool is truncated")
                size = int.from_bytes(header, "big")
                if size > RANKING_MAX_ROW_BYTES or consumed + 8 + size > self._total:
                    raise RankingSpoolError("Ranking spool frame is outside its bounds")
                raw = self._stream.read(size)
                if len(raw) != size:
                    raise RankingSpoolError("Ranking spool is truncated")
                consumed += 8 + size
                yield header + raw
            if consumed != self._total or self._stream.read(1):
                raise RankingSpoolError("Ranking spool contains unexpected bytes")
        except (OSError, ValueError) as exc:
            raise RankingSpoolError("Ranking temporary storage is unavailable") from exc
        finally:
            self._reading = False


_RANKING_INDEX_MAX_CHARGED_BYTES = 128 * 1024 * 1024


class _IncrementalRanking:
    """Experimental single-threaded capture of native candidates to private files."""

    def __init__(self, provisional, final, projection, data_dir, *, summary=False):
        self._provisional = provisional
        self._final = final
        self._projection = projection
        self._summary = summary
        self._fleet_catalogue = _FleetCatalogue()
        self._data_dir = data_dir
        self._offsets: list[tuple[tuple[Any, ...], int, int, bytes]] = []
        self._total = 0
        self._next_space_check = _RANKING_SPACE_CHECK_BYTES
        self._finished = False
        self._ordered = False
        self._failed = False
        self._index_bytes = sys.getsizeof(self._offsets)

    def add(self, candidate: Candidate | ranking_refresh.ReusedRow) -> None:
        if self._finished or self._ordered or self._failed:
            raise RankingSpoolError("Ranking capture is already complete")
        try:
            count = len(self._offsets) + 1
            if count > RANKING_MAX_ROWS:
                raise RankingCapacityExceeded("rows", count, RANKING_MAX_ROWS)
            self._add_encoded(candidate)
        except BaseException:
            self._failed = True
            raise

    def _add_encoded(self, candidate: Candidate | ranking_refresh.ReusedRow) -> None:
        try:
            order = (
                candidate.source.order
                if isinstance(candidate, ranking_refresh.ReusedRow)
                else _candidate_rank_key(candidate)
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise RankingKeyRejected("Ranking index key cannot be constructed") from exc
        if any(type(value) not in (int, float, str) for value in order):
            raise RankingKeyRejected("Ranking index key contains an unsupported type")
        if any(type(value) is float and math.isnan(value) for value in order):
            raise RankingKeyRejected("Ranking index key contains an unsupported value")
        # Account conservatively for the tuple, each retained primitive, the
        # four-field offset tuple, two integer objects, digest and list growth.
        charge = (
            sys.getsizeof(order)
            + sum(sys.getsizeof(value) for value in order)
            + sys.getsizeof((None, None, None, None))
            + 2 * sys.getsizeof(1 << 63)
            + sys.getsizeof(bytes(32))
            + 64
        )
        if self._index_bytes + charge > _RANKING_INDEX_MAX_CHARGED_BYTES:
            raise RankingCapacityExceeded("index bytes", self._index_bytes + charge, _RANKING_INDEX_MAX_CHARGED_BYTES)
        if isinstance(candidate, ranking_refresh.ReusedRow):
            refresh = ranking_refresh.active.get()
            if refresh is None or refresh.pending is not candidate:
                raise RankingDataRejected("Ranking reuse was not verified in this source snapshot")
            refresh.pending = None
            frame = candidate.frame
        else:
            values = (
                ranking_candidate_row(candidate, self._projection, fleet_catalogue=self._fleet_catalogue)
                if self._summary
                else materialize_candidate(candidate, self._projection, display_facts=True).as_row()
            )
            try:
                _row, frame = repo.encode_candidate_frame(1, values)
            except repo.CandidateWriteError as exc:
                raise RankingDataRejected("Ranking candidate cannot be encoded") from exc
        if len(frame) - 8 > RANKING_MAX_ROW_BYTES:
            raise RankingCapacityExceeded("row bytes", len(frame) - 8, RANKING_MAX_ROW_BYTES)
        total = self._total + len(frame)
        if total > RANKING_MAX_SPOOL_BYTES:
            raise RankingCapacityExceeded("total bytes", total, RANKING_MAX_SPOOL_BYTES)
        try:
            offset = self._provisional.tell()
            if self._provisional.write(frame) != len(frame):
                raise RankingSpoolError("Ranking temporary storage could not write a complete frame")
            if total >= self._next_space_check:
                if shutil.disk_usage(self._data_dir).free < _RANKING_DISK_RESERVE:
                    raise RankingSpoolError("Ranking temporary storage has insufficient free space")
                self._next_space_check = total + _RANKING_SPACE_CHECK_BYTES
        except OSError as exc:
            raise RankingSpoolError("Ranking temporary storage is unavailable") from exc
        self._offsets.append((order, offset, len(frame), hashlib.sha256(frame).digest()))
        self._index_bytes += charge
        self._total = total

    def prepare_order(self) -> None:
        if self._finished or self._failed:
            raise RankingSpoolError("Ranking capture is already complete")
        if self._ordered:
            return
        try:
            self._offsets.sort(key=lambda item: item[0])
        except TypeError as exc:
            self._failed = True
            raise RankingKeyRejected("Ranking index keys cannot be compared") from exc
        except BaseException:
            self._failed = True
            raise
        self._ordered = True

    def finish(
        self, *, pace: Callable[[], None] | None = None, check_cancel: Callable[[], None] | None = None
    ) -> _RankingSpool:
        if self._finished or self._failed:
            raise RankingSpoolError("Ranking capture is already complete")
        boundary = check_cancel if check_cancel is not None else pace
        if boundary is not None:
            boundary()
        self.prepare_order()
        if boundary is not None:
            boundary()
        self._finished = True
        total, next_space_check = 0, _RANKING_SPACE_CHECK_BYTES
        provisional_prefix = b"[1,"
        try:
            self._provisional.flush()
            for rank, (_order, offset, size, digest) in enumerate(self._offsets, 1):
                if pace is not None and rank % 16 == 1:
                    pace()
                self._provisional.seek(offset)
                frame = self._provisional.read(size)
                if len(frame) != size or size < 8 or int.from_bytes(frame[:8], "big") != size - 8:
                    raise RankingSpoolError("Ranking provisional frame is truncated")
                if hashlib.sha256(frame).digest() != digest:
                    raise RankingSpoolError("Ranking provisional frame changed")
                # The digest identifies the exact canonical row accepted by encode_candidate_frame.
                # Only its leading rank changes. Keep every byte of its evidence and other fields.
                if not frame.startswith(provisional_prefix, 8):
                    raise RankingSpoolError("Ranking provisional frame is invalid")
                prefix = f"[{rank},".encode("ascii")
                suffix = memoryview(frame)[8 + len(provisional_prefix) :]
                payload_size = len(prefix) + len(suffix)
                if payload_size > RANKING_MAX_ROW_BYTES:
                    raise RankingCapacityExceeded("row bytes", payload_size, RANKING_MAX_ROW_BYTES)
                total += 8 + payload_size
                if total > RANKING_MAX_SPOOL_BYTES:
                    raise RankingCapacityExceeded("total bytes", total, RANKING_MAX_SPOOL_BYTES)
                encoded = b"".join((payload_size.to_bytes(8, "big"), prefix, suffix))
                if self._final.write(encoded) != len(encoded):
                    raise RankingSpoolError("Ranking temporary storage could not write a complete frame")
                if total >= next_space_check:
                    if shutil.disk_usage(self._data_dir).free < _RANKING_DISK_RESERVE:
                        raise RankingSpoolError("Ranking temporary storage has insufficient free space")
                    next_space_check = total + _RANKING_SPACE_CHECK_BYTES
            if boundary is not None:
                boundary()
            self._final.flush()
            if shutil.disk_usage(self._data_dir).free < 2 * total + _RANKING_DISK_RESERVE:
                raise RankingSpoolError("Ranking storage has insufficient free space for publication")
        except OSError as exc:
            raise RankingSpoolError("Ranking temporary storage is unavailable") from exc
        return _RankingSpool(self._final, len(self._offsets), total, self._fleet_catalogue.parameter)


@contextmanager
def incremental_ranking(projection: rank_prose.RankProseContext, *, settings: Settings, summary: bool = False):
    """Own both provisional and ordered spools for one experimental capture."""
    data_dir = Path(settings.data_dir).resolve()
    journal_dir = Path(settings.journal_dir).resolve()
    if data_dir == journal_dir or data_dir.is_relative_to(journal_dir):
        raise RankingSpoolError("Ranking temporary storage cannot use the journal directory")
    opened = []
    try:
        try:
            if shutil.disk_usage(data_dir).free < _RANKING_DISK_RESERVE:
                raise RankingSpoolError("Ranking temporary storage has insufficient free space")
            provisional = tempfile.TemporaryFile(mode="w+b", dir=data_dir)
            opened.append(provisional)
            final = tempfile.TemporaryFile(mode="w+b", dir=data_dir)
            opened.append(final)
        except OSError as exc:
            raise RankingSpoolError("Ranking temporary storage is unavailable") from exc
        yield _IncrementalRanking(provisional, final, projection, data_dir, summary=summary)
    finally:
        primary = sys.exception()
        for stream in reversed(opened):
            try:
                stream.close()
            except OSError:
                if primary is not None:
                    primary.add_note("Ranking temporary storage cleanup could not be confirmed")
                logging.getLogger(__name__).warning("Ranking temporary storage cleanup could not be confirmed")


@contextmanager
def spool_ranking(
    candidates: list[Candidate],
    projection: rank_prose.RankProseContext,
    *,
    settings: Settings,
    summary: bool = False,
    checkpoint: Callable[[], None] | None = None,
):
    """Keep exact frames in a private owned file rather than a full encoded tuple.

    Free-space checks are conservative observations, not filesystem reservations.
    The native generated and sorted candidate objects remain in memory.
    """
    fleet_catalogue = _FleetCatalogue()
    if len(candidates) > RANKING_MAX_ROWS:
        raise RankingCapacityExceeded("rows", len(candidates), RANKING_MAX_ROWS)
    data_dir = Path(settings.data_dir).resolve()
    journal_dir = Path(settings.journal_dir).resolve()
    if data_dir == journal_dir or data_dir.is_relative_to(journal_dir):
        raise RankingSpoolError("Ranking temporary storage cannot use the journal directory")
    try:
        if shutil.disk_usage(data_dir).free < _RANKING_DISK_RESERVE:
            raise RankingSpoolError("Ranking temporary storage has insufficient free space")
        stream = tempfile.TemporaryFile(mode="w+b", dir=data_dir)
    except OSError as exc:
        raise RankingSpoolError("Ranking temporary storage is unavailable") from exc
    try:
        total, next_space_check = 0, _RANKING_SPACE_CHECK_BYTES
        try:
            for rank, candidate in enumerate(candidates, start=1):
                if checkpoint is not None and rank % 16 == 1:
                    checkpoint()
                values = (
                    ranking_candidate_row(candidate, projection, fleet_catalogue=fleet_catalogue)
                    if summary
                    else materialize_candidate(candidate, projection, display_facts=True).as_row()
                )
                _row, frame = repo.encode_candidate_frame(rank, values)
                if len(frame) - 8 > RANKING_MAX_ROW_BYTES:
                    raise RankingCapacityExceeded("row bytes", len(frame) - 8, RANKING_MAX_ROW_BYTES)
                total += len(frame)
                if total > RANKING_MAX_SPOOL_BYTES:
                    raise RankingCapacityExceeded("total bytes", total, RANKING_MAX_SPOOL_BYTES)
                if stream.write(frame) != len(frame):
                    raise RankingSpoolError("Ranking temporary storage could not write a complete frame")
                if total >= next_space_check:
                    if shutil.disk_usage(data_dir).free < _RANKING_DISK_RESERVE:
                        raise RankingSpoolError("Ranking temporary storage has insufficient free space")
                    next_space_check = total + _RANKING_SPACE_CHECK_BYTES
            stream.flush()
            if shutil.disk_usage(data_dir).free < 2 * total + _RANKING_DISK_RESERVE:
                raise RankingSpoolError("Ranking storage has insufficient free space for publication")
        except OSError as exc:
            raise RankingSpoolError("Ranking temporary storage is unavailable") from exc
        yield _RankingSpool(stream, len(candidates), total, fleet_catalogue.parameter)
    finally:
        primary = sys.exception()
        try:
            stream.close()
        except OSError:
            # Cleanup cannot undo a confirmed commit or replace its exception.
            if primary is not None:
                primary.add_note("Ranking temporary storage cleanup could not be confirmed")
            logging.getLogger(__name__).warning("Ranking temporary storage cleanup could not be confirmed")


def store(
    conn: sqlite3.Connection,
    settings: Settings,
    candidates: list[Candidate],
    parameters: dict[str, Any],
    reference_system: str | None = None,
    *,
    expected_selection_stamp: str | None = None,
    prose: rank_prose.RankProseContext | None = None,
    precondition: Callable[[sqlite3.Connection], None] | None = None,
) -> int:
    """Range une table de candidats et ses paramètres ; sans langue des termes dans les paramètres, celle de
    `generate` par défaut (les termes actifs), que la pastille de fraîcheur compare à ceux de l'affichage."""
    stamps = {
        candidate.evidence.get("market_selection", {}).get("stamp")
        for candidate in candidates
        if isinstance(candidate.evidence.get("market_selection"), dict)
    }
    if expected_selection_stamp is None and len(stamps) == 1:
        expected_selection_stamp = next(iter(stamps))
    if prose is None:
        captured_terms = parameters.get(TERMS_PARAMETER)
        if captured_terms:
            projection = rank_prose.canonical(captured_terms)
        elif (
            type(candidates) is list
            and candidates
            and all(type(candidate) is _RankedCandidate for candidate in candidates)
        ):
            captures = {candidate._rank_terms_code for candidate in candidates}
            if len(captures) != 1:
                raise ValueError("Captured ranking terms differ; supply an explicit prose context")
            projection = rank_prose.canonical(next(iter(captures)))
        else:
            projection = rank_prose.canonical(terms.current())
    else:
        projection = prose
    parameters = {TERMS_PARAMETER: terms.current(), checks.PARAMETER: checks.SIGNATURE, **parameters}
    parameters[TERMS_PARAMETER] = projection.terms_code
    parameters[rank_prose.PROSE_LANGUAGE_PARAMETER] = projection.lang.code
    parameters[rank_prose.PROSE_VERSION_PARAMETER] = projection.version
    if expected_selection_stamp is not None:
        parameters[market_selection.PARAMETER] = expected_selection_stamp
    role_fingerprints = {
        candidate.evidence.get("role_fingerprint")
        for candidate in candidates
        if candidate.evidence.get("role_fingerprint") is not None
    }
    if len(role_fingerprints) > 1:
        raise CandidateSelectionChanged("Calculation roles differ within the ranking")
    if role_fingerprints:
        parameters["ship_role_fingerprint"] = next(iter(role_fingerprints))
    with repo.candidate_write_transaction(conn):
        if precondition is not None:
            precondition(conn)
        if expected_selection_stamp is not None and (
            market_selection.load(conn).stamp != expected_selection_stamp
            or any(stamp != expected_selection_stamp for stamp in stamps)
        ):
            raise CandidateSelectionChanged("Market selection changed before the ranking could be stored")
        run_id = repo.insert_candidate_run(
            conn,
            generated_at=now_iso(),
            power=settings.power,
            mode=MODE,
            reference_system=reference_system or settings.reference_system,
            parameters=parameters,
            candidate_count=len(candidates),
        )
        for rank, candidate in enumerate(candidates, start=1):
            row = materialize_candidate(candidate, projection, display_facts=prose is not None).as_row()
            repo.insert_candidate(conn, run_id, rank, row)
    return run_id


def encode_ranking(
    candidates: list[Candidate], projection: rank_prose.RankProseContext, *, summary: bool = False
) -> tuple[tuple[Any, ...], ...]:
    """Materialize the exact immutable rows that will be sealed and stored."""
    if len(candidates) > RANKING_MAX_ROWS:
        raise RankingCapacityExceeded("rows", len(candidates), RANKING_MAX_ROWS)
    rows = []
    total = 0
    for rank, candidate in enumerate(candidates, start=1):
        values = (
            ranking_candidate_row(candidate, projection)
            if summary
            else materialize_candidate(candidate, projection, display_facts=True).as_row()
        )
        row, frame = repo.encode_candidate_frame(rank, values)
        total += len(frame)
        if len(frame) - 8 > RANKING_MAX_ROW_BYTES:
            raise RankingCapacityExceeded("row bytes", len(frame) - 8, RANKING_MAX_ROW_BYTES)
        if total > RANKING_MAX_PAYLOAD_BYTES:
            raise RankingCapacityExceeded("total bytes", total, RANKING_MAX_PAYLOAD_BYTES)
        rows.append(row)
    return tuple(rows)


# Conservative bounds for a received ranking and one-time legacy-head inspection.
# Exceeding them refuses admission; they are not measurements of a personal database.
RANKING_MAX_ROWS = 100_000
# Station details are kept intact: a synthetic 5,000-station system uses 2.74 MiB.
# The overall payload and row count remain independently bounded below.
RANKING_MAX_ROW_BYTES = 4 * 1024 * 1024
RANKING_MAX_PAYLOAD_BYTES = 1024 * 1024 * 1024
# On disk, 100,000 canonical frames at roughly 30 KiB each fit with room for
# larger receipts. Frames are checked individually and inserted in bounded batches.
RANKING_MAX_SPOOL_BYTES = 4 * 1024 * 1024 * 1024
RANKING_MAX_PARAMETERS_BYTES = 262_144
RANKING_MAX_HISTORY_RUNS = 10_000
RANKING_MAX_HISTORY_BYTES = 128 * 1024 * 1024
_RANKING_DISK_RESERVE = 512 * 1024 * 1024
_RANKING_SPACE_CHECK_BYTES = 8 * 1024 * 1024
_RANKING_BATCH_ROWS = 128
_RANKING_BATCH_BYTES = 4 * 1024 * 1024
_RANKING_PREFETCH_MIN_BYTES = 2 * _RANKING_BATCH_BYTES
_RANKING_CACHE_MIN_BYTES = 32 * 1024 * 1024


class RankingStoreReport(NamedTuple):
    started_unix_ns: int
    outcome: str
    cache: str
    pruned_runs: int
    offsets: tuple[tuple[str, float], ...]


_store_reports: ContextVar[list[RankingStoreReport] | None] = ContextVar("ranking_store_reports", default=None)


@contextmanager
def capture_store_report():
    """Receive only finished reports for native stores made in this scope."""
    reports: list[RankingStoreReport] = []
    token = _store_reports.set(reports)
    try:
        yield reports
    finally:
        _store_reports.reset(token)


def _clock_ns(clock) -> int:
    try:
        return clock()
    except Exception:  # noqa: BLE001 - a missing clock cannot change the transaction
        return 0


@dataclass(slots=True)
class _StoreTiming:
    started_unix_ns: int = field(default_factory=lambda: _clock_ns(time.time_ns))
    started_ns: int = field(default_factory=lambda: _clock_ns(time.monotonic_ns))
    offsets: dict[str, float] = field(default_factory=dict)
    outcome: str = "failed"
    cache: str = "unchanged"
    pruned_runs: int = 0

    def mark(self, stage: str) -> None:
        try:
            now = time.monotonic_ns()
            if self.started_ns:
                self.offsets[stage] = (now - self.started_ns) / 1_000_000
        except Exception:  # noqa: BLE001 - timing cannot override a commit, rollback or original exception
            pass


@contextmanager
def _measure_store():
    timing = _StoreTiming()
    try:
        yield timing
    finally:
        reports = _store_reports.get()
        if reports is not None:
            try:
                timing.mark("returned")
                reports.append(
                    RankingStoreReport(
                        timing.started_unix_ns,
                        timing.outcome,
                        timing.cache,
                        timing.pruned_runs,
                        tuple(timing.offsets.items()),
                    )
                )
            except Exception:  # noqa: BLE001 - a missing report must preserve the native result
                pass


def _main_cache_size(conn):
    row = conn.execute("PRAGMA main.cache_size").fetchone()
    return row[0] if row is not None else None


def restore_ranking_writer_cache(conn: sqlite3.Connection) -> bool:
    """Restore a tuned writer, or tell its owner to retire it before reuse."""
    if getattr(conn, "_ranking_restore_cache", False):
        try:
            conn.execute("PRAGMA main.cache_size=-2000")
            if _main_cache_size(conn) != -2000:
                return False
        except sqlite3.Error:
            return False
        conn._ranking_restore_cache = False
    return True


def _tune_ranking_cache(conn, rows, timing):
    # The scheduler owns cache recovery. A standalone caller keeps its usual cache.
    if _store_reports.get() is None or type(rows) is not _RankingSpool or rows._total < _RANKING_CACHE_MIN_BYTES:
        return
    try:
        current = _main_cache_size(conn)
        if current is None:
            timing.cache = "unavailable"
        elif current == -2000:
            conn._ranking_restore_cache = True
            conn.execute("PRAGMA main.cache_size=-32768")
            timing.cache = "32mib" if _main_cache_size(conn) == -32768 else "unavailable"
    except sqlite3.Error:
        timing.cache = "unavailable"


@contextmanager
def _ranking_store_writer(conn, timing):
    scope = None
    try:
        timing.mark("requested")
        with repo.candidate_write_transaction(conn) as scope:
            timing.mark("acquired")
            yield
        if scope.committed:
            timing.mark("committed")
            timing.outcome = "committed"
    except repo.CandidateCommitAmbiguous:
        timing.outcome = "commit_unknown"
        raise
    except BaseException:
        if scope is not None and scope.rolled_back:
            timing.outcome = "rolled_back"
        raise
    finally:
        if timing.cache != "unchanged" and not restore_ranking_writer_cache(conn):
            timing.cache = "restore_pending"
        timing.mark("writer_finished")


def _check_ranking_row_context(evidence, projection_version, catalogue, selection_stamp, role_fingerprint):
    packed = evidence.get("mining_ship_options")
    if isinstance(packed, dict) and not recorded_ship_options(packed, catalogue):
        raise RankingDataRejected("Ranking row belongs to a different ship catalogue")
    try:
        row_projection = repo.candidate_projection_version(evidence)
    except repo.CandidateWriteError as exc:
        raise RankingDataRejected("Ranking row projection is unsupported") from exc
    if row_projection != projection_version:
        raise RankingDataRejected("Ranking row projection differs from its capture")
    if evidence.get("role_fingerprint") != role_fingerprint:
        raise RankingDataRejected("Ship roles differ from the ranking context")
    selection = evidence.get("market_selection")
    if not isinstance(selection, dict) or selection.get("stamp") != selection_stamp:
        raise RankingDataRejected("Ranking row belongs to a different market selection")


def prepare_ranking_store(rows, *, receipt, expected_selection_stamp, expected_role_fingerprint, checkpoint=None):
    """Check captured row semantics before reserving the application's writer."""
    from emerit import ranking_admission

    catalogue = None
    if isinstance(rows, _RankingSpool) and rows.ship_catalogue is not None:
        catalogue = received_ship_catalogue(rows.ship_catalogue)
        if catalogue is None:
            raise RankingDataRejected("Invalid ranking ship catalogue")
    context = (receipt.capture.projection_version, catalogue, expected_selection_stamp, expected_role_fingerprint)
    if type(rows) is _RankingSpool:
        key = (receipt, expected_selection_stamp, expected_role_fingerprint, catalogue and catalogue["digest"])
        if rows._prepared_for is None or rows._prepared_for[0] != key:
            digest = repo.candidate_payload_hasher()
            prefetch = _RankingSpool.uses_prefetch(rows)
            sealed = ranking_admission.captured_frame_hashes(receipt) if prefetch else None
            hashes = bytearray() if prefetch and sealed is None else None
            with closing(_RankingSpool._checked_rows(rows, captured_hashes=sealed)) as checked:
                for row, frame, evidence in checked:
                    if checkpoint is not None and row[0] % 64 == 1:
                        checkpoint()
                    _check_ranking_row_context(evidence, *context)
                    digest.update(frame)
                    if hashes is not None:
                        hashes.extend(hashlib.sha256(frame).digest())
            if len(rows) != receipt.count or digest.hexdigest() != receipt.payload_digest:
                raise repo.CandidateWriteError("The prepared candidate payload differs from its capture")
            rows._prepared_for = key, bytes(hashes) if hashes is not None else sealed
    else:
        for row in rows:
            _check_ranking_row_context(json.loads(row[-1]), *context)
    return catalogue


def store_received(
    conn: sqlite3.Connection,
    settings: Settings,
    rows: tuple[tuple[Any, ...], ...] | _RankingSpool,
    parameters: dict[str, Any],
    reference_system: str | None,
    *,
    receipt: Any,
    current_context: Mapping[str, Any],
    expected_selection_stamp: str,
    expected_role_fingerprint: str | None,
    prose: rank_prose.RankProseContext,
    precondition: Callable[[sqlite3.Connection], None] | None = None,
    prune_keep: int | None = None,
) -> tuple[int, Any]:
    """Store only the already sealed rows under their native snapshot admission."""
    from emerit import ranking_admission
    from emerit.storage.ranking_display import publication_guard

    if type(rows) not in (tuple, _RankingSpool):
        rows = tuple(islice(rows, min(receipt.count, RANKING_MAX_ROWS) + 1))
    if type(rows) is tuple and any(type(row) is not tuple for row in rows):
        raise repo.CandidateWriteError("The received rows differ from the sealed ranking")
    stored = {TERMS_PARAMETER: prose.terms_code, checks.PARAMETER: checks.SIGNATURE, **parameters}
    stored[ranking_admission.MINING_POLICY_PARAMETER] = ranking_admission.MINING_POLICY_VERSION
    stored[ranking_admission.CARGO_POLICY_PARAMETER] = ranking_admission.CARGO_POLICY_VERSION
    stored[ranking_admission.BGS_PRICE_POLICY_PARAMETER] = ranking_admission.BGS_PRICE_POLICY_VERSION
    projection_version = receipt.capture.projection_version
    try:
        stored_projection = repo.candidate_projection_version(stored)
    except repo.CandidateWriteError as exc:
        raise RankingDataRejected("Ranking projection is unsupported") from exc
    if RANKING_PROJECTION_PARAMETER in stored and stored_projection != projection_version:
        raise RankingDataRejected("Ranking projection differs from its capture")
    if projection_version is not None:
        stored[RANKING_PROJECTION_PARAMETER] = projection_version
    stored[TERMS_PARAMETER] = prose.terms_code
    stored[rank_prose.PROSE_LANGUAGE_PARAMETER] = prose.lang.code
    stored[rank_prose.PROSE_VERSION_PARAMETER] = prose.version
    stored[market_selection.PARAMETER] = expected_selection_stamp
    catalogue = prepare_ranking_store(
        rows,
        receipt=receipt,
        expected_selection_stamp=expected_selection_stamp,
        expected_role_fingerprint=expected_role_fingerprint,
    )
    if len(rows) != receipt.count:
        raise repo.CandidateWriteError("The received row count differs from the sealed ranking")
    if catalogue is not None:
        stored[FLEET_CATALOGUE_PARAMETER] = deepcopy(catalogue)
    else:
        stored.pop(FLEET_CATALOGUE_PARAMETER, None)
    if expected_role_fingerprint is not None:
        stored["ship_role_fingerprint"] = expected_role_fingerprint
    else:
        stored.pop("ship_role_fingerprint", None)
    with _measure_store() as timing, publication_guard(conn):
        with _ranking_store_writer(conn, timing):
            if precondition is not None:
                precondition(conn)
            ranking_market_selection(conn, expected_selection_stamp)
            admission = ranking_admission.admit_store(conn, receipt, current_context=current_context)
            _tune_ranking_cache(conn, rows, timing)
            run_id = repo.insert_candidate_run(
                conn,
                generated_at=now_iso(),
                power=settings.power,
                mode=MODE,
                reference_system=reference_system or settings.reference_system,
                parameters=stored,
                candidate_count=len(rows),
                creation=admission.creation,
            )
            timing.mark("header")
            if type(rows) is _RankingSpool:
                try:
                    with closing(rows.batches()) as batches:
                        frame_hashes = rows._prepared_for[1]
                        if frame_hashes is None:
                            for batch in batches:
                                repo.insert_candidate_frames(conn, run_id, batch, creation=admission.creation)
                        else:
                            repo.insert_candidate_batches(
                                conn, run_id, batches, creation=admission.creation, frame_hashes=frame_hashes
                            )
                except repo.CandidateFrameError as exc:
                    raise RankingSpoolError("Ranking spool frame is invalid") from exc
            else:
                for row in rows:
                    repo.insert_encoded_candidate(conn, run_id, row, creation=admission.creation)
            timing.mark("inserted")
            ranking_admission.finish_payload(admission)
            timing.mark("sealed")
            if prune_keep is not None:
                timing.pruned_runs = repo.prune_candidate_runs(conn, keep=prune_keep)
            timing.mark("pruned")
        publication = ranking_admission.complete_store(admission)
        timing.mark("receipt")
        timing.outcome = "published"
        return run_id, publication


def _fmt_age(hours: float | None) -> str:
    if hours is None:
        return "?"
    if hours < 48:
        return f"{hours:.0f} h"
    return f"{hours / 24:.0f} j"


def _fmt_fortress(c: Candidate) -> str:
    """Carrier forteresse : « - » hors Stronghold (sans objet), « ? » inconnu, sinon absent ou présent."""
    return {"sans objet": "-", "inconnu": "?"}.get(c.carrier_status, c.carrier_status)[:8]


def _fmt_score(c: Candidate) -> str:
    if c.merits_per_hour_est is None:
        return "-"
    return f"{scoring.fmt_merits(c.merits_per_hour_est)} {c.score_confidence or '?'}"


def _fmt_part(c: Candidate) -> str:
    if c.best_share is not None:
        return f"{c.best_share:.0%}"
    if c.best_prior is not None:
        return f"~{c.best_prior:.0%}"
    return "-"


def _fmt_dist(value: float | None) -> str:
    return "?" if value is None else f"{value:.0f}"


def _verification_flags(c: Candidate) -> str:
    """C carrier absent vérifié, R RES confirmé par un drop, T teneur mesurée, E emplacements vus, V vente appariée."""
    flags = []
    if c.carrier_status == "absent":
        flags.append("C")
    if c.res_source in ("drop", "note") and c.site_kind != "body":
        flags.append("R")
    if c.best_share is not None:
        flags.append("T")
    if c.locations_seen:
        flags.append("E")
    if c.merits_per_ton is not None:
        flags.append("V")
    return " ".join(flags) or "-"


def _trials_summary(c: Candidate) -> str:
    parts = [f"{c.trials} session(s)"]
    if c.tons_per_hour is not None:
        parts.append(f"{c.tons_per_hour:.0f} t/h")
    if c.merits_per_ton is not None:
        parts.append(f"{c.merits_per_ton:.1f} mérites/t")
    if c.merits_per_hour is not None:
        parts.append(f"{c.merits_per_hour:.0f} mérites/h")
    return ", ".join(parts)


def render(candidates: list[Candidate], *, top: int, now: datetime | None = None) -> str:
    moment = now or datetime.now(UTC)
    lines: list[str] = []
    shown = [c for c in candidates if c.status != "exclu"][:top]
    header = (
        f"{'#':>3} {'Système':<26} {'AL':>5} {'Front':>6} {'Puissance / état':<30} {'PP':>4} {'RES':<5} {'Site':<16}"
        f" {'Station (pad, sl)':<34} {'Marchandise':<12} {'Prix':>9} {'Part':>5} {'Demande':>8} {'Score':>9}"
        f" {'Âge':>5}"
        f" {'Fortress':<8}"
        f" {'Vérif':<8} {'Statut':<21}"
    )
    lines.append(header)
    lines.append("-" * len(header))
    goal_seen = False
    for rank, c in enumerate(shown, start=1):
        # l'état Powerplay dans les termes du terminal (`cli.install_terms`), jamais la clé brute (« Exploited »)
        state = terms.term("pp_state", c.powerplay_state) if c.powerplay_state else "?"
        power = f"{c.controlling_power or '?'} / {state}"
        pp_age = _fmt_age(age_hours(moment, c.pp_observed_at))
        station = "-"
        if c.best_station:
            dist = next((o["dist_ls"] for o in c.alternatives if o["station"] == c.best_station), None)
            station = f"{c.best_station[:20]} ({c.best_station_pad}, {_fmt_dist(dist)} sl)"
        if c.site_kind == "body":
            rings = c.site_label or "-"
        else:
            rings = _labels(c.ring_classes) if c.ring_classes else "-"
            if c.site_summary is None and c.ring_classes:
                rings += " ?"
        price = "-" if c.best_sell_price is None else f"{c.best_sell_price}{'*' if c.community_goal else ''}"
        goal_seen = goal_seen or c.community_goal is not None
        lines.append(
            f"{rank:>3} {c.system_name[:26]:<26} {_fmt_dist(c.distance_ly):>5}"
            f" {_fmt_dist(c.frontline_distance_ly):>6} {power[:30]:<30} {pp_age:>4}"
            f" {terms.term('site', c.res_level, short=True) if c.res_level else '-':<8} {rings[:16]:<16}"
            f" {station[:34]:<34}"
            f" {terms.term('commodity', c.best_commodity, short=True)[:12] if c.best_commodity else '-':<12}"
            f" {price:>9} {_fmt_part(c):>5}"
            f" {c.best_demand if c.best_demand is not None else '-':>8} {_fmt_score(c):>9}"
            f" {_fmt_age(age_hours(moment, c.best_price_observed_at)):>5} {_fmt_fortress(c):<8}"
            f" {_verification_flags(c):<8} {status_label(c.status):<21}"
        )
        lines.append(f"    Powerplay : {context_text(c.as_row())}")
        if c.site_summary:
            lines.append(f"    site : {c.site_summary}")
        if c.planetary_summary:
            lines.append(f"    corps posables : {c.planetary_summary}")
        if c.prospect_summary:
            lines.append(f"    teneur mesurée : {c.prospect_summary}")
        if c.verified:
            lines.append(f"    vérifié par toi : {' ; '.join(c.verified)}")
        if c.trials:
            lines.append(f"    essais ici : {_trials_summary(c)}")
        if c.checklist:
            lines.append(f"    {status_label('à vérifier')} : {' ; '.join(c.checklist)}")
        if c.reasons:
            lines.append(f"    notes : {' ; '.join(c.reasons)}")
        alternatives = [o for o in c.alternatives if o["usable"] and o["commodity"] != c.best_commodity][:3]
        if alternatives:
            lines.append(
                "    alternatives : "
                + " ; ".join(
                    f"{terms.term('commodity', o['commodity'], short=True)} {o['sell_price']} cr/t"
                    f" (demande {o['demand']}, {o['station'][:20]})"
                    for o in alternatives
                )
            )
    excluded = [c for c in candidates if c.status == "exclu"]
    lines.append("")
    if shown and all(c.distance_ly is None for c in shown):
        lines.append("distance à la référence inconnue : `emerit markets` résout ses coordonnées.")
    if goal_seen:
        lines.append(
            "* prix soutenu par un objectif communautaire en cours (voir notes) ; « ? » : anneau du RES non identifié."
        )
    elif any(c.site_summary is None and c.ring_classes and c.site_kind != "body" for c in shown):
        lines.append("« ? » après les anneaux : anneau du RES non identifié, classes de tout le système.")
    if any(c.merits_per_hour_est is not None for c in shown):
        lines.append(
            "Score : mérites par heure théoriques, lettre de confiance A mesuré ici, B tes mesures, C fichier de"
            " règles (formule communautaire) ; détail dans la fiche."
        )
    if any(c.best_prior is not None for c in shown):
        lines.append(prose.text(N_("« ~ » indique une présence estimée au laser pour cette classe d’anneau.")))
    lines.append(
        f"{len(candidates)} systèmes évalués"
        f" (minage {methods_label(candidates[0].mining_methods) if candidates else '?'}) :"
        f" {sum(1 for c in candidates if c.status == 'recommandable')} vérifiés,"
        f" {sum(1 for c in candidates if c.status == 'à vérifier')} à confirmer sur place, {len(excluded)} écartés"
        f" ({len(shown)} affichés)."
    )
    reasons: dict[str, int] = {}
    for c in excluded:
        key = c.reasons[0].split(":")[0].strip() if c.reasons else "raison inconnue"
        reasons[key] = reasons.get(key, 0) + 1
    for key, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
        lines.append(f"  écartés, {key} : {count}")
    return "\n".join(lines)


def generate_messages(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    *,
    now: datetime | None = None,
    commodities: frozenset[str] | None = None,
    methods: frozenset[str] | None = None,
    pace: Callable[[], None] | None = None,
    reference_system: str | None = None,
    terms_lang: str | None = None,
    selection: market_selection.Snapshot | None = None,
    rules_source: prose.RuleSource | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    _stream_sink: Callable[[Candidate], None] | None = None,
    _local_scope: local_ranking_scope.Scope | None = None,
    _local_selection: Callable[[local_ranking_scope.Selection], None] | None = None,
) -> list[Candidate]:
    """Compose once through the native public evaluator, then close the scope."""
    with prose.structured(rules_source), scoring.reuse_ranking_penalties(rules):
        return generate(
            conn,
            settings,
            rules,
            now=now,
            commodities=commodities,
            methods=methods,
            pace=pace,
            reference_system=reference_system,
            terms_lang=terms_lang,
            selection=selection,
            role_snapshot=role_snapshot,
            **({"_stream_sink": _stream_sink} if _stream_sink is not None else {}),
            **(
                {"_local_scope": _local_scope, "_local_selection": _local_selection}
                if _local_scope is not None or _local_selection is not None
                else {}
            ),
        )


def evaluate_one_messages(
    conn: sqlite3.Connection,
    address: int,
    name: str | None,
    settings: Settings,
    rules: GameRules,
    *,
    now: datetime | None = None,
    commodities: frozenset[str] | None = None,
    methods: frozenset[str] | None = None,
    reference_system: str | None = None,
    activities: frozenset[str] | None = None,
    selection: market_selection.Snapshot | None = None,
    rules_source: prose.RuleSource | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    activity_target_rules: dict[str, tuple[applied_rules.ActivityTargetRule, ...]] | None = None,
) -> Candidate:
    """Compose once through the native public evaluator, then close the scope."""
    with prose.structured(rules_source):
        return evaluate_one(
            conn,
            address,
            name,
            settings,
            rules,
            now=now,
            commodities=commodities,
            methods=methods,
            reference_system=reference_system,
            activities=activities,
            selection=selection,
            role_snapshot=role_snapshot,
            activity_target_rules=activity_target_rules,
        )


def evaluate_system_messages(
    conn: sqlite3.Connection,
    address: int,
    fallback_name: str | None,
    settings: Settings,
    rules: GameRules,
    now: datetime,
    reference: tuple[float, float, float] | None,
    allowed: frozenset[str] | None = None,
    goals: Goals | None = None,
    methods: frozenset[str] | None = None,
    calibration: scoring.Calibration | None = None,
    territory: Territory | None = None,
    penalties: Mapping[int, Any] | None = None,
    penalty_readings: PenaltyReadings | None = None,
    focus: Mapping[tuple[int, str], bool] | None = None,
    carriers: Mapping[str, list[tuple[float, float, float]]] | None = None,
    means: Mapping[str, int] | None = None,
    squadron: Mapping[str, str] | None = None,
    activities: frozenset[str] | None = None,
    followed_faction: str | None = None,
    loop_context: power_loops.LoopContext | None = None,
    fleet: repo.Fleet | None = None,
    selection: market_selection.Snapshot | None = None,
    *,
    rules_source: prose.RuleSource | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    role_loops: Mapping[str, power_loops.LoopContext] | None = None,
) -> Candidate:
    """Compose once through the native public evaluator, then close the scope."""
    with prose.structured(rules_source):
        return evaluate_system(
            conn,
            address,
            fallback_name,
            settings,
            rules,
            now,
            reference,
            allowed=allowed,
            goals=goals,
            methods=methods,
            calibration=calibration,
            territory=territory,
            penalties=penalties,
            penalty_readings=penalty_readings,
            focus=focus,
            carriers=carriers,
            means=means,
            squadron=squadron,
            activities=activities,
            followed_faction=followed_faction,
            loop_context=loop_context,
            fleet=fleet,
            selection=selection,
            role_snapshot=role_snapshot,
            role_loops=role_loops,
        )
