# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Essais dérivés des journaux : visites de systèmes, sessions de minage, ventes de minerai et mérites.

Tout est recalculé à partir des événements retenus dans `journal_events`, sans rien demander au jeu ni
au réseau. Les tables dérivées (`system_visits`, `mining_sessions`, `sales`) sont reconstruites quand de
nouveaux événements sont arrivés ou quand les paramètres de dérivation changent : elles ne sont jamais
la source de vérité, les journaux le restent.

Ce que la dérivation établit, et ce qu'elle n'établit pas :

- une visite est bornée par les événements de position (`Location`, `FSDJump`, `CarrierJump`) et par
  l'arrêt du jeu ; elle porte l'état Powerplay vu à l'arrivée ;
- l'absence de carrier forteresse n'est vérifiée que par un honk (`FSSDiscoveryScan`) suivi d'un temps
  de présence minimal sans signal de carrier (règles `[verification]`). Mesuré sur les journaux réels :
  les signaux de carrier suivent le honk immédiatement dans la moitié des cas, plusieurs minutes après
  dans les autres ;
- un drop sur un RES (`SupercruiseDestinationDrop` puis `SupercruiseExit` sur un anneau) vérifie le site
  et le rattache à un anneau ;
- une session de minage va de la sortie de supercroisière sur un anneau au premier événement qui la clôt
  (supercroisière, amarrage, saut, mort, arrêt) ou à une inactivité prolongée ; ses tonnes sont les
  `MiningRefined` ;
- une vente de minerai est un `MarketSell` d'une marchandise minable au prix d'achat moyen nul (le thé
  ramassé dans une épave ne compte pas) ; ses mérites sont ceux du `PowerplayMerits` qui la suit dans la fenêtre
  d'appariement, sauf si un autre générateur de mérites retenu s'intercale. Les mérites ne sont jamais
  supposés : sans appariement, la vente reste sans mérites ;
- un `PowerplayMerits` ne vaut que ce qu'il fait avancer au compteur du jeu : dans une rafale, le jeu écrit
  plusieurs lignes tirées du même instantané et la somme des gains annoncés dépasse ce qu'il a réellement
  donné (voir `Deriver._real_merits`) ;
- un meurtre ou une prime ne nomme que sa victime : c'est son dernier scan complet (`ShipTargeted`) qui dit pour
  quelle puissance elle volait et à quel rang, et donc si c'est un kill de puissance ou un simple crime.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from functools import cache
from itertools import zip_longest
from statistics import median
from typing import Any, Protocol

from emerit import i18n, mining_attribution, outings, pledge, terms
from emerit.catalog import (
    DROP_SITE_CLASSES,
    RES_SIGNAL_CLASSES,
    classify_signal,
    commodity_symbol,
    mining_tool_signature,
    ship_name,
)
from emerit.config import Settings
from emerit.i18n import N_, Lang
from emerit.journal import power_goods
from emerit.journal.cargo import construction_delivery
from emerit.loops import FLOOD
from emerit.powerplay import activity_for, canonical_power, cycle_id, iso_utc, parse_timestamp, present_powers
from emerit.prospect_aggregate import MAX_EVENTS, ProspectAggregate
from emerit.prospect_aggregate import from_json as prospect_aggregate_from_json
from emerit.prospect_event import interpret as interpret_prospect
from emerit.rules import (
    CONVERSION_EPSILON,
    METHOD_LABELS,
    GameRules,
    RhinoRules,
    load_rules,
    merits_before_advantage,
    merits_with_advantage,
)
from emerit.storage import db, repo

# Derivation revisions for persisted aggregates:
# 26: separate assignments, constrain bounty and scan matching, and require local Power presence for acquisition.
# 27: require refined cargo for mined sales and distinguish power-agent awards from ordinary bounties.
# 28: reclaim data hand-in bursts, bound rescue objects by item type and group bounties by system and effect.
# 29: close interrupted mining sessions on reconnect and transfer the site when work resumes at the same position.
# 30: cap payable tonnes by available cargo when a sale empties the hold.
# 31: track deployed Rhino outings, collections and rigs, distinguishing vehicle transfers and refinery overflow.
# 32: separate weekly assignment components when the journal breaks down a combined award.
# 33: track ejected ore by vehicle and record when combined cargo fills the ship.
# 34: retain first and last collection times and infer rig count from mean gaps excluding pauses.
# 35: extend award matching for large sales while retaining the shorter donation window.
# 36: include system penalties when estimating flooded-market resale merits.
# 44: identify compromised beacons and stop carrying a hunting ground past departure.
# 45: the settlement contact also emits PowerplayDeliver, without any cargo movement.
DERIVE_VERSION = 45
# A synthetic 1,000-mineral sample occupies about 0.46 MiB. Larger documents
# remain unknown above this bounded storage and read limit.
PROSPECT_EVENT_MAX_BYTES = 4 * 1024 * 1024
META_KEY = "trials_state"
QUAY_META_KEY = "trials_quay_cargo"  # reliquat sorti de la raffinerie à quai, encore en soute
BACKLOG_META_KEY = "trials_backlog_cargo"  # tonnes rendues après une place libérée soute pleine, encore en soute
ARRIVAL_EVENTS = frozenset({"Location", "FSDJump", "CarrierJump"})
MINING_EVENTS = frozenset({"MiningRefined", "ProspectedAsteroid", "LaunchDrone"})
# contenu de la soute : total relevé par le jeu (`Cargo`), cargaison larguée et ramassée
HOLD_EVENTS = frozenset({"Cargo", "EjectCargo", "CollectCargo", "ColonisationContribution"})
SHIP_EVENTS = frozenset({"Loadout", "LoadGame"})  # vaisseau et outillage courants, pour dater les débits
# le véhicule planétaire : sa sortie et son retour bornent une session au sol (`[mining.rhino]`) ; le corps survolé dit
# où il est descendu
VEHICLE_EVENTS = frozenset({"LaunchSRV", "DockSRV", "SRVDestroyed"})
BODY_EVENTS = frozenset({"ApproachBody", "LeaveBody"})
# Événements retenus qui rapportent eux-mêmes des mérites : s'ils s'intercalent, la vente n'est pas appariée.
# les scans ne rendent rien et ne valent aucun crédit : ils se comptent à l'action
SCAN_KINDS = frozenset({"ship_scan", "datalink_scan", "power_delivery", "holoscreen", "crime_kill", "power_kill"})
# les meurtres : leurs mérites leur reviennent même quand un scan s'écrit entre le kill et eux
KILL_KINDS = frozenset({"crime_kill", "power_kill"})
HANDIN_KINDS = {
    "PowerplayDeliver": "power_delivery",
    "ShipTargeted": "ship_scan",
    "DataScanned": "datalink_scan",
    "MultiSellExplorationData": "cartography",
    "SellExplorationData": "cartography",
    "SellOrganicData": "exobiology",
    "SearchAndRescue": "salvage",
    "HoloscreenHacked": "holoscreen",
    "CommitCrime": "crime_kill",
}


def _handin_value(ev: Mapping[str, Any], event: str) -> tuple[int, int | None, str | None]:
    """Crédits, nombre d'unités et libellé d'une remise, selon la forme que le jeu lui donne."""
    if event == "SellOrganicData":
        samples = [b for b in (ev.get("BioData") or []) if isinstance(b, Mapping)]
        value = sum(int(b.get("Value", 0)) + int(b.get("Bonus", 0)) for b in samples)
        return value, len(samples) or None, "échantillons biologiques"
    if event == "MultiSellExplorationData":
        # les mérites suivent la valeur brute des données, pas ce que la station te verse : la commission
        # et la prime de première découverte ne les changent pas (mesuré, 11 ventes du 21 août 2026)
        systems = [s for s in (ev.get("Discovered") or []) if isinstance(s, Mapping)]
        return int(ev.get("BaseValue") or 0), len(systems) or None, f"{len(systems)} système(s) vendu(s)"
    if event == "SellExplorationData":
        systems = ev.get("Systems") or []
        return int(ev.get("BaseValue") or 0), len(systems) or 1, "vente système par système"
    if event == "SearchAndRescue":
        return (
            int(ev.get("Reward") or 0),
            _int(ev.get("Count")),
            _text(ev.get("Name_Localised")) or _text(ev.get("Name")),
        )
    if event == "PowerplayDeliver":
        # une livraison se compte à l'unité livrée ; la collecte, elle, ne paie rien
        return 0, _int(ev.get("Count")) or 1, _text(ev.get("Type_Localised")) or _text(ev.get("Type"))
    if event == "ShipTargeted":
        # un scan ne rapporte pas de crédits : ce qui le décrit est le rang du pilote scanné
        return 0, 1, _text(ev.get("PilotRank")) or "rang inconnu"
    if event == "DataScanned":
        return 0, 1, _text(ev.get("Type"))
    if event == "HoloscreenHacked":
        # un holo-écran ne vaut aucun crédit : ce qui le décrit est la puissance qu'il affichait
        return 0, 1, _text(ev.get("PowerBefore"))
    if event == "CommitCrime":
        # seul le meurtre paie des mérites ; le reste (voies de fait, amarrage, tapage) ne compte pas
        return 0, 1, _text(ev.get("Faction"))
    return 0, None, None


MERIT_SOURCES = frozenset(
    {
        "Bounty",
        "FactionKillBond",
        "CapShipBond",
        "MissionCompleted",
        "MultiSellExplorationData",
        "SellExplorationData",
        "SellOrganicData",
        "RedeemVoucher",
        "SearchAndRescue",
        "PowerplayDeliver",
        power_goods.RECEIPT,
        "CommunityGoalReward",
        # les scans paient aussi : un vaisseau scanné jusqu'au bout, une liaison de données d'un mégavaisseau
        "ShipTargeted",
        "DataScanned",
        "HoloscreenHacked",
        "CommitCrime",
    }
)
DERIVED_EVENTS = frozenset(
    ARRIVAL_EVENTS
    | MINING_EVENTS
    | MERIT_SOURCES
    | SHIP_EVENTS
    | HOLD_EVENTS
    | VEHICLE_EVENTS
    | BODY_EVENTS
    | set(pledge.EVENTS)
    | {
        "Shutdown",
        "Died",
        "GameModeChange",
        "FSSDiscoveryScan",
        "FSSAllBodiesFound",
        "FSSSignalDiscovered",
        "SupercruiseDestinationDrop",
        "SupercruiseExit",
        "SupercruiseEntry",
        "Docked",
        "Undocked",
        "MarketSell",
        "Powerplay",  # relevé de mérites écrit à chaque chargement : il recale la ligne d'eau
        "PowerplayMerits",
        "CommunityGoal",
        "CargoTransfer",
    }
)
DROP_EXIT_WINDOW = timedelta(seconds=10)
SALE_ATTRIBUTION_WINDOW = timedelta(hours=24)
# la sorte des mérites d'une affectation Powerplay, rangée dans `handins` sans événement de remise ni activité (D195)
ASSIGNMENT_KIND = repo.ASSIGNMENT_KIND
# les remises qui se comptent à l'action ou à l'unité, et ce qu'une seule peut payer au plus (`merit_ceilings`)
CEILING_KINDS = {"ship_scan", "datalink_scan", "holoscreen", "power_delivery", "salvage"}
# les événements qui peuvent payer des mérites dans les secondes qui suivent : ils retiennent un gain rond qu'ils
# pourraient expliquer (`assignment_capacity`). Le Bilan les lit aussi, pour juger comme la dérivation
ASSIGNMENT_SOURCES = (
    "MarketSell",
    "Bounty",
    "CommitCrime",
    "ShipTargeted",
    "DataScanned",
    "HoloscreenHacked",
    "PowerplayDeliver",
    power_goods.RECEIPT,
    "SearchAndRescue",
    "MissionCompleted",
    "SellExplorationData",
    "MultiSellExplorationData",
    "SellOrganicData",
    "RedeemVoucher",
    "CommunityGoalReward",
    "FactionKillBond",
    "CapShipBond",
)


def _ceiling(rules: GameRules, key: str, units: float = 1.0) -> float:
    """Ce qu'une source paie au plus (`[verification.merit_ceilings]`) pour `units` unités ; sans plafond connu, rien
    ne la borne."""
    value = rules.verification.merit_ceilings.get(key)
    return math.inf if value is None else float(value) * max(0.0, units)


def is_murder(ev: Mapping[str, Any]) -> bool:
    """Only murder is a possible source of crime merits. Jurisdictions are not additional kills."""
    return ev.get("CrimeType") == "murder"


def assignment_capacity(rules: GameRules, event: str, ev: Mapping[str, Any]) -> tuple[timedelta, float] | None:
    """La fenêtre où un événement peut encore payer ses mérites, et ce qu'il peut payer au plus, avantage d'escadron
    compris ; None pour un événement qui ne paie rien.

    Sales, bounties, kills, scans, deliveries and rescues have award ceilings. Other paying events with no known
    ceiling retain any otherwise eligible award in their attribution window."""
    verification = rules.verification
    follow = timedelta(seconds=verification.handin_follow_seconds)
    kill = timedelta(seconds=verification.bounty_pairing_seconds)
    murder = timedelta(seconds=verification.bounty_fallback_seconds)
    pairing = timedelta(seconds=verification.merits_pairing_seconds)
    agent = verification.power_kill_unit_max * max(rules.power_kills.rank_weights.values(), default=9.0)
    if event == "MarketSell":
        total, tons = float(_int(ev.get("TotalSale")) or 0), float(_int(ev.get("Count")) or 0)
        return pairing, max(_ceiling(rules, "sale_kcr", total / 1000.0), _ceiling(rules, "sale_ton", tons))
    if event == "Bounty":
        reward = _int(ev.get("TotalReward"))
        if reward is None:
            reward = sum(_int(r.get("Reward")) or 0 for r in ev.get("Rewards") or [] if isinstance(r, Mapping))
        # une prime ordinaire paie au plus son montant au taux le plus bas admis ; celle d'un agent, son rang
        return kill, max(float(reward or 0) / verification.bounty_rate_min, agent)
    if event == "CommitCrime":
        if not is_murder(ev):
            return None
        return murder, agent + verification.power_kill_unit_max * rules.power_kills.crime_share
    if event in ("ShipTargeted", "DataScanned", "HoloscreenHacked"):
        key = {"ShipTargeted": "ship_scan", "DataScanned": "datalink_scan", "HoloscreenHacked": "holoscreen"}[event]
        return follow, _ceiling(rules, key)
    if event == power_goods.RECEIPT:
        # A valid on-foot receipt can be the only record of a contact hand-in.
        receipt = power_goods.project({**ev, "event": event})
        return (follow, math.inf) if receipt and receipt.get("MicroResources") else None
    if event in ("PowerplayDeliver", "SearchAndRescue"):
        if event == "PowerplayDeliver" and power_goods.delivery_symbol(ev.get("Type")):
            # There is no established per-item ceiling for these on-foot resources.
            return follow, math.inf
        key = "power_delivery"
        if event == "SearchAndRescue":
            # un plafond par objet quand il est connu (débris d'épave, nacelles), celui d'une boîte noire sinon
            named = f"salvage:{str(ev.get('Name') or '').lower()}"
            key = named if named in rules.verification.merit_ceilings else "salvage"
        return follow, _ceiling(rules, key, float(_int(ev.get("Count")) or 1))
    if event == "MissionCompleted":
        donated = _int(ev.get("Donated"))
        if donated:
            return pairing, _ceiling(rules, "donation_million", donated / 1_000_000.0)
        return pairing, math.inf  # une mission de soutien paie selon sa taille, sans échelle connue
    if event in ("FactionKillBond", "CapShipBond"):
        return kill, math.inf
    if event in ASSIGNMENT_SOURCES:
        return follow, math.inf  # données vendues, bon encaissé, objectif communautaire : sans échelle connue
    return None


def _rate_key(bounty: Bounty) -> tuple[int | None, str | None]:
    """Où se lit le taux d'une prime : son système et son effet, le taux changeant avec l'effet (D195)."""
    return bounty.system_address, bounty.pp_activity


# une rafale de mérites se suit de proche en proche : deux lignes à plus de 15 s l'une de l'autre n'en font pas une
# (`Deriver._merit_run`, `AssignmentWatch`)
HANDIN_LEAD = timedelta(seconds=15)
# les ventes de données dont le jeu écrit les mérites AVANT l'événement de vente (mesuré le 22 septembre 2026 : un
# `PowerplayMerits` par système, ou par espèce, puis la vente)
DATA_SALES = frozenset({"SellExplorationData", "MultiSellExplorationData", "SellOrganicData"})


def handin_ceiling(rules: GameRules, event: str, ev: Mapping[str, Any]) -> float:
    """Return the maximum merits a hand-in can account for, using its units and the configured per-item ceilings.
    Unbounded hand-ins return infinity. Derivation, assignment matching and the Recap use this same limit.
    """
    if HANDIN_KINDS.get(event) not in CEILING_KINDS:
        return math.inf
    found = assignment_capacity(rules, event, ev)
    return math.inf if found is None else found[1]


class AssignmentWatch:
    """Recognize candidate assignment awards when the journal records a round merit gain without a plausible
    preceding source. Keep ambiguous awards with their source. A later data hand-in can reclaim a continuous
    burst of preceding awards. Derivation and Recap share this attribution.
    """

    def __init__(self, rules: GameRules) -> None:
        self.rules = rules
        self.sources: list[tuple[datetime, float]] = []  # (fin de la fenêtre, ce que la source paie au plus)
        self.last_line: datetime | None = None  # dernière ligne de mérites jugée : la rafale en cours
        self.run: list[tuple[datetime, int, Any]] = []  # les affectations de la rafale en cours, avec leur repère
        self.reclaimed: list[tuple[datetime, int, Any]] = []  # celles qu'une vente de données vient de reprendre

    def saw(self, event: str, ev: Mapping[str, Any], moment: datetime) -> None:
        """Retient un événement qui peut payer des mérites dans les secondes qui suivent ; une vente de données reprend
        les affectations de la rafale qui la précède (`reclaim`)."""
        found = assignment_capacity(self.rules, event, ev)
        if found is not None:
            self.sources.append((moment + found[0], found[1]))
        if event in DATA_SALES:
            # une vente sans valeur ne paie rien : elle ne reprend rien (la dérivation ne la retient pas)
            near = self.last_line is not None and moment - self.last_line <= HANDIN_LEAD
            worth = _handin_value(ev, event)[0] > 0
            self.reclaimed = list(self.run) if near and worth else []
            self.run = []

    def is_assignment(self, gained: int, moment: datetime, advantage: float = 0.0, token: Any = None) -> bool:
        """Ce gain réel est-il une affectation ? Rond avant l'avantage d'escadron (`advantage`, celui qui vaut à cet
        instant), entre `assignment_min` et `assignment_max`, et plus grand que ce que paierait toute source encore dans
        sa fenêtre. `token` : ce qui permettra à l'appelant de retrouver ce gain si une vente de données le reprend."""
        if self.last_line is None or moment - self.last_line > HANDIN_LEAD:
            self.run = []  # la rafale précédente est finie : aucune vente de données ne la reprendra
        self.last_line = moment
        self.sources = [source for source in self.sources if source[0] >= moment]
        if not self.would_be(gained, moment, advantage):
            return False
        self.run.append((moment, gained, token))
        return True

    def would_be(self, gained: int, moment: datetime, advantage: float = 0.0) -> bool:
        """Le verdict d'`is_assignment`, sans rien retenir de ce gain : rond avant l'avantage d'escadron, dans les
        bornes, et plus grand que ce que paierait toute source encore dans sa fenêtre à cet instant."""
        verification = self.rules.verification
        before = int(merits_before_advantage(gained, advantage))
        if not verification.assignment_min <= before <= verification.assignment_max:
            return False
        if before % max(1, verification.assignment_step):
            return False
        return not any(capacity >= gained for end, capacity in self.sources if end >= moment)

    def reclaim(self) -> list[tuple[datetime, int, Any]]:
        """Les gains jugés affectations que la vente de données qui vient d'être vue reprend (instant, mérites,
        repère), une seule fois."""
        taken, self.reclaimed = self.reclaimed, []
        return taken


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _station_of(ev: dict[str, Any]) -> dict[str, Any]:
    return {
        "market_id": _int(ev.get("MarketID")),
        "station_name": _text(ev.get("StationName")),
        "station_type": _text(ev.get("StationType")),
    }


def rounded_rig_rate(rate: float) -> float:
    """Keep positive throughput below display precision for the fill-time calculation."""
    return round(rate, 1) or rate


def tons_per_hour(tons: int, seconds: int, *, per_rig: bool = False) -> float | None:
    """Débit horaire ; indéfini sous une minute de session ou sans tonne raffinée."""
    if tons <= 0 or seconds < 60:
        return None
    rate = tons / seconds * 3600.0
    return rounded_rig_rate(rate) if per_rig else round(rate, 1)


# --- structures dérivées ---------------------------------------------------------------------------


@dataclass(slots=True)
class Visit:
    visit_id: int
    system_address: int | None
    star_system: str | None
    arrived_at: str
    arrival_event: str
    controlling_power: str | None
    powerplay_state: str | None
    cycle_id: int
    first_event_id: int
    last_event_id: int
    last_event_at: str
    left_at: str | None = None
    honk_at: str | None = None
    honk_progress: float | None = None
    non_body_count: int | None = None
    all_bodies_at: str | None = None
    carrier_seen_at: str | None = None
    carrier_name: str | None = None
    res_classes: list[str] = field(default_factory=list)
    res_drops: int = 0
    last_res_drop: dict[str, Any] | None = None
    res_drop_list: list[dict[str, Any]] = field(default_factory=list)
    docked: list[dict[str, Any]] = field(default_factory=list)
    # la faction qui contrôle le système (l'avantage de faction de l'escadron y vaut) et les puissances présentes
    # (`present_powers`, None si l'arrivée ne les écrit pas) : ni l'une ni les autres ne vont en base
    system_faction: str | None = None
    powers: frozenset[str] | None = None

    def as_row(self) -> dict[str, Any]:
        return {
            "visit_id": self.visit_id,
            "system_address": self.system_address,
            "star_system": self.star_system,
            "arrived_at": self.arrived_at,
            "left_at": self.left_at,
            "last_event_at": self.last_event_at,
            "arrival_event": self.arrival_event,
            "controlling_power": self.controlling_power,
            "powerplay_state": self.powerplay_state,
            "cycle_id": self.cycle_id,
            "honk_at": self.honk_at,
            "honk_progress": self.honk_progress,
            "non_body_count": self.non_body_count,
            "all_bodies_at": self.all_bodies_at,
            "carrier_seen_at": self.carrier_seen_at,
            "carrier_name": self.carrier_name,
            "res_classes": _json(self.res_classes),
            "res_drops": self.res_drops,
            "last_res_drop": _json(self.last_res_drop) if self.last_res_drop else None,
            "res_drop_list": _json(self.res_drop_list),
            "docked": _json(self.docked),
            "first_event_id": self.first_event_id,
            "last_event_id": self.last_event_id,
        }


@dataclass(slots=True)
class Session:
    session_id: int
    visit_id: int
    system_address: int | None
    star_system: str | None
    body_id: int | None
    body_name: str | None
    res_class: str | None
    threat: int | None
    started_at: str
    ended_at: str | None = None
    end_reason: str = ""
    refined: dict[str, int] = field(default_factory=dict)
    prospected: int = 0
    prospect_summary: dict[str, dict[str, float]] = field(default_factory=dict)
    prospect_events: ProspectAggregate = field(default_factory=ProspectAggregate)
    prospectors: int = 0
    collectors: int = 0
    last_mining_at: str | None = None
    last_mining_dt: datetime | None = None
    ship: str | None = None
    tools: str | None = None
    # le véhicule qui mine au sol (`mev_rhino`, `[mining.rhino]`) ; None : le vaisseau. Une session au véhicule est une
    # sortie, de `LaunchSRV` à `DockSRV` : ses récoltes pleines (une par cycle de foreuse) et ses foreuses, lues à leur
    # rythme (`RhinoRules.rigs`, None pour un essai de moins de `min_collections` récoltes)
    vehicle: str | None = None
    vehicle_launched_at: str | None = None
    loop_time_known: bool = True
    collections: int = 0
    rigs: int | None = None
    burst_tons: int = 0
    burst_start: datetime | None = None
    last_refined_dt: datetime | None = None
    collection_starts: list[datetime] = field(default_factory=list)
    # le minerai que la session a raffiné puis largué (`EjectCargo`), par marchandise ; et, pendant une sortie du
    # véhicule, l'instant où le vaisseau et lui portaient ensemble ce que la soute du vaisseau peut prendre : il ne
    # s'amarre qu'avec ce qui y tient, ce qu'il mine ensuite sera largué (`[mining.rhino] dock_fits_ship_hold`)
    ejected: dict[str, int] = field(default_factory=dict)
    hold_full_at: str | None = None
    # la première et la dernière tonne raffinée : une sortie du véhicule s'y lit en trois temps, l'installation (de la
    # sortie à la première tonne), le travail (de la première à la dernière) et le retour à bord (`RhinoWork`)
    first_tonne_at: str | None = None
    last_tonne_at: str | None = None

    @property
    def tons(self) -> int:
        return sum(self.refined.values())

    @property
    def active(self) -> bool:
        return self.tons > 0 or self.prospected > 0 or self.prospectors > 0

    @property
    def duration_s(self) -> int:
        if self.ended_at is None:
            return 0
        return max(0, int((parse_timestamp(self.ended_at) - parse_timestamp(self.started_at)).total_seconds()))

    def as_row(self) -> dict[str, Any]:
        duration = self.duration_s
        return {
            "session_id": self.session_id,
            "visit_id": self.visit_id,
            "system_address": self.system_address,
            "star_system": self.star_system,
            "body_id": self.body_id,
            "body_name": self.body_name,
            "res_class": self.res_class,
            "threat": self.threat,
            "started_at": self.started_at,
            "ended_at": self.ended_at or self.started_at,
            "end_reason": self.end_reason,
            "duration_s": duration,
            "tons": self.tons,
            "refined": _json(self.refined),
            "prospected": self.prospected,
            "prospect_summary": _json(self.prospect_summary),
            "prospect_event_summary": (
                self.prospect_events.to_json(max_bytes=PROSPECT_EVENT_MAX_BYTES) if self.prospected else None
            ),
            "prospectors": self.prospectors,
            "collectors": self.collectors,
            "tons_per_hour": tons_per_hour(self.tons, duration),
            "ship": self.ship,
            "tools": self.tools,
            "vehicle": self.vehicle,
            "vehicle_launched_at": self.vehicle_launched_at,
            "collections": self.collections,
            "rigs": self.rigs,
            "ejected": _json(self.ejected),
            "hold_full_at": self.hold_full_at,
            "first_tonne_at": self.first_tonne_at,
            "last_tonne_at": self.last_tonne_at,
        }

    @property
    def ejected_tons(self) -> int:
        return sum(self.ejected.values())

    def collect(self, moment: datetime, rules: RhinoRules) -> None:
        """Une tonne raffinée par le véhicule : elle prolonge la récolte en cours (moins de `collection_gap_seconds`
        depuis la précédente) ou en ouvre une nouvelle."""
        last = self.last_refined_dt
        if last is None or (moment - last).total_seconds() > rules.collection_gap_seconds:
            self.close_collection(rules)
            self.burst_start = moment
        self.burst_tons += 1
        self.last_refined_dt = moment

    def close_collection(self, rules: RhinoRules) -> None:
        """La récolte en cours se referme : pleine (`full_collection_tons`), elle compte un cycle de foreuse."""
        if self.burst_start is not None and self.burst_tons >= rules.full_collection_tons:
            self.collections += 1
            self.collection_starts.append(self.burst_start)
        self.burst_tons = 0
        self.burst_start = None

    def settle_rigs(self, rules: RhinoRules) -> None:
        """La sortie s'achève : sa dernière récolte, puis ses foreuses lues au rythme de ses récoltes pleines."""
        self.close_collection(rules)
        starts = self.collection_starts
        gaps = [(b - a).total_seconds() / 60.0 for a, b in zip(starts, starts[1:], strict=False)]
        self.rigs = rules.rigs(gaps)


@dataclass(frozen=True, slots=True)
class RhinoWork:
    """Separate deployment, working time and reboarding in observed Rhino outings. Working time spans the first to
    last collection and includes transfers to the ship. Estimate per-rig throughput across outings, using the
    latest rig count and charging fixed costs once per outing.
    """

    sorties: int
    tons: int
    per_rig: float  # t/h au travail, par foreuse
    rigs: int  # tes foreuses à la dernière sortie mesurée
    setup_seconds: float  # médiane : de la sortie à la première tonne
    end_seconds: float  # médiane : de la dernière tonne au retour à bord
    latest_at: str

    @property
    def rate(self) -> float:
        """Le débit au travail de tes foreuses d'aujourd'hui (t/h)."""
        return rounded_rig_rate(self.per_rig * self.rigs)

    @property
    def overhead_seconds(self) -> float:
        """Ce qu'une sortie coûte en plus de son travail : l'installation et le retour à bord."""
        return self.setup_seconds + self.end_seconds

    def as_dict(self) -> dict[str, Any]:
        return {
            "sorties": self.sorties,
            "tons": self.tons,
            "per_rig": self.per_rig,
            "rigs": self.rigs,
            "rate": self.rate,
            "setup_s": round(self.setup_seconds),
            "end_s": round(self.end_seconds),
            "latest_at": self.latest_at,
        }


def _column(row: Any, name: str) -> Any:
    keys = row.keys() if hasattr(row, "keys") else ()
    return row[name] if name in keys else None


def _sortie_launch(row: Any) -> str | None:
    """Older in-memory session records predate explicit launch evidence."""
    return row["vehicle_launched_at"] if "vehicle_launched_at" in row.keys() else row["started_at"]


def _returned_to_ship(row: Any) -> bool:
    return "end_reason" not in row.keys() or row["end_reason"] == "retour à bord"


def rhino_work(rows: Iterable[Any]) -> RhinoWork | None:
    """Tes sorties mesurées du Rhino (sessions au véhicule dont les foreuses sont lues, avec leur première et leur
    dernière tonne) en trois temps (`RhinoWork`) ; None sans elles. Une sortie de moins d'une minute de travail ne dit
    aucun débit."""
    tons = 0
    rig_seconds = 0.0
    setups: dict[str, float] = {}
    ends: dict[str, float] = {}
    measured: set[str] = set()
    latest: tuple[str, int] | None = None
    for row in rows:
        rigs = _column(row, "rigs")
        first, last = _column(row, "first_tonne_at"), _column(row, "last_tonne_at")
        launch = _sortie_launch(row)
        if not _column(row, "vehicle") or not launch or not first or not last:
            continue
        try:
            launched = parse_timestamp(str(row["started_at"]))
            docked = parse_timestamp(str(row["ended_at"]))
            begin, finish = parse_timestamp(str(first)), parse_timestamp(str(last))
        except (ValueError, TypeError):
            continue
        if row["started_at"] == launch:
            setups[launch] = max(0.0, (begin - launched).total_seconds())
        if _returned_to_ship(row):
            ends[launch] = max(0.0, (docked - finish).total_seconds())
        work = (finish - begin).total_seconds()
        if work < 60 or not rigs:
            continue
        measured.add(launch)
        tons += int(row["tons"] or 0)
        rig_seconds += work * int(rigs)
        started = str(row["started_at"])
        if latest is None or started > latest[0]:
            latest = (started, int(rigs))
    setup_samples = [setups[key] for key in measured & setups.keys()]
    end_samples = [ends[key] for key in measured & ends.keys()]
    if not tons or rig_seconds <= 0 or latest is None or not setup_samples or not end_samples:
        return None
    return RhinoWork(
        sorties=len(measured),
        tons=tons,
        per_rig=rounded_rig_rate(tons / (rig_seconds / 3600.0)),
        rigs=latest[1],
        setup_seconds=float(median(setup_samples)),
        end_seconds=float(median(end_samples)),
        latest_at=latest[0],
    )


def whole_sortie_measured(row: Any) -> bool:
    if not row["rigs"] or not _returned_to_ship(row):
        return False
    launch = _sortie_launch(row)
    # Historical totals predate individual tonne timestamps. Keep their measured duration without assigning a launch.
    return launch == row["started_at"] or (launch is None and not row["first_tonne_at"] and not row["last_tonne_at"])


def whole_sortie_rate_per_rig(rows: Sequence[Any]) -> float | None:
    """Measure tons per rig-hour including setup and return on the admitted sorties."""
    rows = [row for row in rows if whole_sortie_measured(row)]
    return tons_per_hour(
        sum(row["tons"] for row in rows),
        sum(row["duration_s"] * row["rigs"] for row in rows),
        per_rig=True,
    )


@dataclass(slots=True)
class RefinedCargo:
    """Tonnes grouped by their payment conditions, in one physical hold."""

    quay: dict[str, int] = field(default_factory=dict)
    backlog: dict[str, int] = field(default_factory=dict)
    paid: dict[str, int] = field(default_factory=dict)

    def move(self, symbol: str, count: int, target: RefinedCargo | None = None) -> None:
        """Move or discard the ineligible tonnes first, as for a deposit on a carrier."""
        for source, destination in (
            (self.quay, target.quay if target else None),
            (self.backlog, target.backlog if target else None),
            (self.paid, target.paid if target else None),
        ):
            taken = min(source.get(symbol, 0), count)
            if taken > 0:
                source[symbol] -= taken
                count -= taken
                if destination is not None:
                    destination[symbol] = destination.get(symbol, 0) + taken


@dataclass(slots=True)
class Sortie:
    """Une sortie du véhicule planétaire, de `LaunchSRV` à `DockSRV` : il mine au sol dans sa propre soute
    (`RhinoRules.vehicles`), que les transferts de cale vident vers le vaisseau (`CargoTransfer`, `toship`)."""

    vehicle: str
    launched_at: str | None
    capacity: int | None
    system_address: int | None = None
    body_id: int | None = None
    body_name: str | None = None
    segment_started_at: str | None = None
    count: int | None = 0
    refined: dict[str, int] = field(default_factory=dict)  # minerai raffiné encore dans cette soute
    ore: RefinedCargo = field(default_factory=RefinedCargo)

    @property
    def full(self) -> bool:
        return self.capacity is not None and self.count is not None and self.count >= self.capacity

    def move(self, change: int) -> None:
        """A movement changes a measured hold but cannot establish its initial contents."""
        if self.count is not None:
            self.count = max(0, self.count + change)

    def observe_count(self, count: int) -> None:
        """A total can disprove previously held ore without identifying which mineral left."""
        self.count = count
        missing = sum(self.refined.values()) - count
        if missing > 0:
            for symbol, held in self.refined.items():
                removed = min(held, missing)
                self.refined[symbol] -= removed
                self.ore.move(symbol, removed)

    def same_site(self, address: int | None, body_id: int | None, name: str | None) -> bool:
        if address is None or address != self.system_address:
            return False
        pairs = ((self.body_id, body_id), (self.body_name, name))
        comparisons = [old == new for old, new in pairs if old is not None and new is not None]
        return bool(comparisons) and all(comparisons)


@dataclass(slots=True)
class Sale:
    sale_id: int
    event_id: int
    visit_id: int
    sold_at: str
    market_id: int | None
    station_name: str | None
    station_type: str | None
    system_address: int | None
    star_system: str | None
    controlling_power: str | None
    powerplay_state: str | None
    pp_activity: str | None
    commodity: str
    tons: int
    sell_price: int | None
    total_sale: int | None
    avg_price_paid: int | None
    mined: bool
    session_id: int | None = None
    loop_s: int | None = None
    merits: int | None = None
    merits_event_id: int | None = None
    # origine du minerai (session attribuée) et ce que la règle Powerplay prévoit : 1 mérites, 0 rien, None inconnu
    mined_here: bool | None = None
    # minerai repris dans la cale d'un porte-vaisseaux avant la vente : il ne paie plus de mérites
    from_carrier: bool = False
    # tonnes de la vente sorties de la raffinerie une fois amarré : elles ne paient aucun mérite (mesuré)
    quay_tons: int = 0
    # tonnes de la vente rendues par la raffinerie juste après une place libérée soute pleine : traitées pendant
    # que la soute était pleine, elles ne paient pas non plus (mesuré boucle par boucle, compte approché)
    backlog_tons: int = 0
    mined_system_address: int | None = None
    # mérites attendus : la loi complète, pénalités du système, cible du jour relevée et avantage d'escadron compris
    expected_merits: float | None = None
    # les mêmes si le système avait été la cible du jour de ta puissance, quand aucun relevé ne dit ce jour-là : une
    # vente payée à ce niveau trahit une cible non relevée (None : jour relevé, ou vente hors sape)
    expected_focused: float | None = None
    rule_expects: int | None = None
    donation_overlap: bool = False
    payment_lookahead_until: datetime | None = None
    dock_number: int | None = None
    earning_power: str | None = None

    def as_row(self) -> dict[str, Any]:
        per_ton = round(self.merits / self.tons, 2) if self.merits is not None and self.tons > 0 else None
        per_hour = None
        if self.merits is not None and self.loop_s is not None and self.loop_s >= 60:
            per_hour = round(self.merits / (self.loop_s / 3600.0), 1)
        return {
            "sale_id": self.sale_id,
            "event_id": self.event_id,
            "session_id": self.session_id,
            "visit_id": self.visit_id,
            "sold_at": self.sold_at,
            "market_id": self.market_id,
            "station_name": self.station_name,
            "station_type": self.station_type,
            "system_address": self.system_address,
            "star_system": self.star_system,
            "controlling_power": self.controlling_power,
            "powerplay_state": self.powerplay_state,
            "pp_activity": self.pp_activity,
            "commodity": self.commodity,
            "tons": self.tons,
            "sell_price": self.sell_price,
            "total_sale": self.total_sale,
            "avg_price_paid": self.avg_price_paid,
            "mined": int(self.mined),
            "merits": self.merits,
            "merits_event_id": self.merits_event_id,
            "merits_per_ton": per_ton,
            "loop_s": self.loop_s,
            "merits_per_hour": per_hour,
            "mined_here": None if self.mined_here is None else int(self.mined_here),
            "from_carrier": int(self.from_carrier),
            "quay_tons": self.quay_tons,
            "backlog_tons": self.backlog_tons,
            "mined_system_address": self.mined_system_address,
            "expected_merits": self.expected_merits,
            "expected_focused": self.expected_focused,
            "rule_expects": self.rule_expects,
            "donation_overlap": int(self.donation_overlap),
        }

    def live_row(self, now: datetime) -> dict[str, Any]:
        if self.merits is not None and self.payment_lookahead_until is not None and now <= self.payment_lookahead_until:
            return {**replace(self, merits=None, merits_event_id=None).as_row(), "payment_pending": True}
        return self.as_row()


class SaleLawLike(Protocol):
    """Ce que la dérivation demande à la loi des mérites d'une vente (`score.SaleLaw`) : les termes qui valent à
    l'instant de la vente (coefficient, multiplicateur de pénalités du système, avantage d'escadron) et tes jours
    ciblés relevés."""

    @property
    def focus(self) -> Mapping[tuple[int, str], tuple[bool, str | None] | bool]: ...

    def terms(self, address: int | None, state: str | None, activity: str | None, moment: str) -> Any: ...


@dataclass(slots=True)
class Handin:
    """Ce que tu as rendu à une station, et les mérites que ça a payés.

    Trois remises paient des mérites, et seulement dans un système de ta puissance : données cartographiques
    (Cartographie universelle), échantillons biologiques (Vista Genomics) et sauvetage rendu au contact. Le jeu
    écrit les mérites JUSTE AVANT l'événement de vente, un par système vendu pour la cartographie : la rafale qui
    précède la remise est donc la sienne."""

    handin_id: int
    event_id: int
    visit_id: int | None
    handed_at: str
    moment: datetime
    system_address: int | None
    star_system: str | None
    controlling_power: str | None
    powerplay_state: str | None
    pp_activity: str | None
    kind: str
    detail: str | None
    items: int | None
    credits: int
    merits: int | None = None
    # (événement, gain) des mérites pris par la remise : rendus à un don quand la visite établit qu'ils sont les siens
    merit_events: list[tuple[int, int]] = field(default_factory=list)
    # ce qu'elle peut payer au plus (`handin_ceiling`), hors de la table
    ceiling: float = math.inf

    def as_row(self) -> dict[str, Any]:
        return {
            "handin_id": self.handin_id,
            "event_id": self.event_id,
            "visit_id": self.visit_id,
            "handed_at": self.handed_at,
            "system_address": self.system_address,
            "star_system": self.star_system,
            "controlling_power": self.controlling_power,
            "powerplay_state": self.powerplay_state,
            "pp_activity": self.pp_activity,
            "kind": self.kind,
            "detail": self.detail,
            "items": self.items,
            "credits": self.credits,
            "merits": self.merits,
        }


@dataclass(slots=True)
class Bounty:
    """Un kill primé et les mérites que le jeu a payés juste après.

    Les mérites d'une prime tombent À LA DESTRUCTION, pas à l'encaissement (fil « Powerplay 2.0 Activités »,
    17 décembre 2025) : le `PowerplayMerits` qui suit le `Bounty` dans la fenêtre d'appariement les porte. Ils
    ne paient qu'en acquisition et en renforcement — en déstabilisation, seulement contre Archon Delaine, qui y est
    vulnérable. Un agent abattu chez toi sans que le journal écrive le kill (`Deriver._silent_kill`) y figure
    aussi, à zéro crédit."""

    bounty_id: int
    event_id: int
    visit_id: int
    killed_at: str
    moment: datetime
    system_address: int | None
    star_system: str | None
    controlling_power: str | None
    powerplay_state: str | None
    pp_activity: str | None
    victim_faction: str | None
    victim_rank: str | None  # rang de combat lu au dernier scan complet de la victime, s'il y en a eu un
    target: str | None
    site: str | None
    amount: int
    merits: int | None = None
    merits_event_id: int | None = None
    # One kill can yield separate merit lines for its faction rewards. Track which reward indices are still unpaid.
    rewards: tuple[int, ...] = ()
    unpaid: list[int] = field(default_factory=list)

    def as_row(self) -> dict[str, Any]:
        return {
            "bounty_id": self.bounty_id,
            "event_id": self.event_id,
            "visit_id": self.visit_id,
            "killed_at": self.killed_at,
            "system_address": self.system_address,
            "star_system": self.star_system,
            "controlling_power": self.controlling_power,
            "powerplay_state": self.powerplay_state,
            "pp_activity": self.pp_activity,
            "victim_faction": self.victim_faction,
            "victim_rank": self.victim_rank,
            "target": self.target,
            "site": self.site,
            "amount": self.amount,
            "merits": self.merits,
            "merits_event_id": self.merits_event_id,
        }


@dataclass(slots=True)
class Donation:
    """A completed credit donation mission and its associated merits. The system's merit rate applies to the
    donated amount, rounded down. System and bubble penalties apply. The target power's mining-sale
    vulnerability does not affect donations.
    """

    donation_id: int
    event_id: int
    visit_id: int
    completed_at: str
    moment: datetime
    system_address: int | None
    star_system: str | None
    controlling_power: str | None
    powerplay_state: str | None
    pp_activity: str | None
    faction: str | None
    amount: int
    merits: int | None = None
    merits_event_id: int | None = None
    dock_number: int | None = None

    def as_row(self) -> dict[str, Any]:
        return {
            "donation_id": self.donation_id,
            "event_id": self.event_id,
            "visit_id": self.visit_id,
            "completed_at": self.completed_at,
            "system_address": self.system_address,
            "star_system": self.star_system,
            "controlling_power": self.controlling_power,
            "powerplay_state": self.powerplay_state,
            "pp_activity": self.pp_activity,
            "faction": self.faction,
            "amount": self.amount,
            "merits": self.merits,
            "merits_event_id": self.merits_event_id,
        }


# --- automate de dérivation ------------------------------------------------------------------------


class Deriver:
    """Transforme la suite chronologique des événements retenus en visites, sessions et ventes."""

    def __init__(
        self,
        settings: Settings,
        rules: GameRules,
        focus: Mapping[tuple[int, str], tuple[bool, str | None] | bool] | None = None,
        lost_races: frozenset[int] = frozenset(),
        squadron: Mapping[str, str] | None = None,
        parts: Mapping[int, tuple[int, ...]] | None = None,
    ) -> None:
        self.settings = settings
        self.pledged_power: str | None = None
        self.rules = rules
        self.lost_races = lost_races  # `PowerplayMerits` qu'une ligne suivante contredit (voir `lost_races`)
        self.parts = dict(parts or {})  # les lignes que le jeu détaille juste après (voir `merit_parts`)
        # ton escadron (`repo.squadron_state`) : l'avantage de mérites qui valait à chaque gain, retiré avant de juger
        # une affectation ou la loi d'une prime ; le suivi temps réel le reçoit avec la loi (`set_law`)
        self.squadron: dict[str, str] = dict(squadron or {})
        self.watch = AssignmentWatch(rules)  # les sources qui peuvent encore payer : une affectation n'en a aucune
        # (système, jour du jeu) -> ciblé, d'après tes relevés : une vente faite un jour où le système était ciblé
        # porte le bonus « Focused Undermining » en plus du bonus général, ce qui change les mérites attendus
        self.focus = dict(focus or {})
        # la loi des mérites d'une vente (`score.SaleLaw`) : pénalités du système et avantage d'escadron des mérites
        # attendus. Elle s'ajuste sur les ventes dérivées : la reconstruction la pose après coup (`rebuild`), le suivi
        # temps réel la reçoit du moteur (`set_law`). Sans elle, les mérites attendus sont ceux de la loi seule.
        self.law: SaleLawLike | None = None
        self.visits: list[Visit] = []
        self.sessions: list[Session] = []
        self.sales: list[Sale] = []
        self.visit: Visit | None = None
        self.session: Session | None = None
        # un chargement du jeu (`LoadGame`) attend sa position : la session qu'elle ferme l'est par une reconnexion, et
        # celle qui reprend ensuite au même endroit, sans sortie de supercroisière, en garde le site (système, anneau,
        # RES, menace)
        self.reloading = False
        self.resume: tuple[int | None, int | None, str | None, str | None, int | None] | None = None
        self.station: dict[str, Any] | None = None
        self.pending_drop: tuple[datetime, str, int | None] | None = None
        self.pending_sales: list[tuple[Sale, datetime]] = []
        # marchandise -> moment où elle est revenue d'un porte-vaisseaux dans ta cale : ce minerai-là ne
        # paie plus de mérites (mesuré le 17 septembre 2026)
        self.carrier_cargo: dict[str, datetime] = {}
        # marchandise -> tonnes sorties de la raffinerie une fois amarré, encore en soute : les bacs pleins qui
        # attendaient de la place, libérés quand la vente la fait, ne paient aucun mérite (mesuré)
        self.ship_ore = RefinedCargo()
        self.quay_cargo = self.ship_ore.quay
        # tonnes raffinées en vol, qui paient : elles quittent la soute avant les tonnes sans mérite (D177)
        self.paid_cargo = self.ship_ore.paid
        # (vaisseau, marchandise) -> dernière session qui en a raffiné : le système d'extraction d'une tonne encore en
        # soute, même vendue au-delà de la fenêtre d'attribution d'une vente
        self.refined_from: dict[tuple[int | str | None, str], Session] = {}
        # Keep refined tonnes per ship and commodity: switching ships leaves mined cargo in the parked hold.
        self.hull: int | str | None = None
        self.refined_held: dict[int | str | None, dict[str, int]] = {}
        # soute : capacité (`Loadout`) et contenu, recalé sur chaque total relevé par le jeu (`Cargo`) quand il
        # s'écarte de plus de deux tonnes ou à quai (le jeu écrit ce total avec un léger décalage), pour savoir
        # quand elle est pleine pendant le minage
        self.capacity: int | None = None
        self.cargo_count: int | None = None
        # la sortie du véhicule planétaire en cours, et le corps où le vaisseau est descendu (sortie de supercroisière
        # sur une planète, approche, position au chargement) : une session au sol y mine (`[mining.rhino]`)
        self.sortie: Sortie | None = None
        self._suspended_sortie: Sortie | None = None
        self._loaded_srv: str | None = None
        self._loaded_srv_count: int | None = None
        self.planet: tuple[int | None, str | None] | None = None
        # places libérées soute pleine (drone lancé ou largué, cargaison larguée) : [instant, places restantes].
        # La raffinerie y vide aussitôt ce qu'elle a traité en attendant ; ces tonnes-là ne paient pas.
        self.freed_full: list[list[Any]] = []
        # marchandise -> tonnes ainsi rendues, encore en soute
        self.backlog_cargo = self.ship_ore.backlog
        self.ship: str | None = None
        self.tools: str | None = None
        self.goals: dict[int, dict[str, Any]] = {}
        # dons de crédits : tous, puis ceux de la visite en cours et les mérites non appariés à une vente qui les
        # suivent dans la fenêtre d'appariement, résolus ensemble quand la visite s'achève
        # taux déjà vus, par système et par effet (`Bounty.rate_key`) : ils guident l'appariement
        self.bounty_rates: dict[tuple[int | None, str | None], list[float]] = {}
        # bornes de R (crédits par mérite avant l'avantage d'escadron) que les primes payées posent, par système et
        # par effet
        self.bounty_bounds: dict[tuple[int | None, str | None], tuple[float, float]] = {}
        self.merit_accounts = pledge.MeritAccounts()
        self.merit_account = 0
        self.merit_tops: dict[int, int] = {}
        # les onze autres puissances : une prime portée sur l'une d'elles n'est pas une prime de pirate
        self.rival_powers = frozenset(rules.headquarters) - {str(canonical_power(settings.power) or settings.power)}
        self.operation = False  # mode Opération : ses mérites n'appartiennent à aucun système de la carte
        self.drop_site: str | None = None  # dernier lieu où tu as droppé, terrain des primes qui suivent
        self.handins: list[Handin] = []
        self.pending_handin: Handin | None = None
        self.pending_merit_at = datetime.min.replace(tzinfo=UTC)
        # pilotes scannés jusqu'au bout dans le système en cours : nom -> (puissance, rang de combat)
        self.pilots: dict[str, tuple[str | None, str | None]] = {}
        # rangs des agents d'autres puissances scannés pendant la visite : rang -> leur puissance
        self.agent_ranks: dict[str, str] = {}
        # unités des agents déjà vues : par système, puis par (activité, état) pour un système encore jamais mesuré
        self.power_units: dict[int | None, list[float]] = {}
        self.power_units_by_state: dict[tuple[str | None, str | None], list[float]] = {}
        # dernier meurtre : sa rafale lui revient même si le scan de la cible suivante s'écrit avant elle
        self.pending_kill: Handin | None = None
        self.pending_kill_at = datetime.min.replace(tzinfo=UTC)
        # mérites (moment, gain, événement) qui attendent la remise qui les explique
        self.loose_merits: list[tuple[datetime, int, int]] = []
        # une rafale de données s'étale sur quelques secondes avant la vente ; le sauvetage paie juste après
        self.handin_lead = HANDIN_LEAD
        self.handin_follow = timedelta(seconds=rules.verification.handin_follow_seconds)
        self.last_handin_at: datetime | None = None
        self.bounties: list[Bounty] = []
        self.pending_bounties: list[Bounty] = []  # primes dont les mérites ne sont pas encore arrivés
        self.donations: list[Donation] = []
        self.visit_donations: list[Donation] = []
        self.donation_merits: list[tuple[datetime, int, int]] = []
        self.checkable_sales: list[tuple[Sale, datetime, int, int]] = []
        self.open_quayside_sales: list[tuple[Sale, datetime]] = []
        self.sale_offers: dict[int, set[int]] = {}
        self.award_docks: dict[int, int | None] = {}
        self.idle = timedelta(minutes=rules.verification.mining_idle_minutes)
        self.pairing = timedelta(seconds=rules.verification.merits_pairing_seconds)
        # les dons gardent leur fenêtre courte quand celle des ventes s'élargit pour les grosses ventes (D230)
        self.donation_window = timedelta(seconds=rules.verification.donation_merits_follow_seconds)
        # les mérites d'une prime tombent au kill, dans la seconde : fenêtre plus courte que celle des ventes
        self.bounty_pairing = timedelta(seconds=rules.verification.bounty_pairing_seconds)
        # With no exact payout match, accept awards only inside the shorter fallback window. Later lines can belong
        # to scans of subsequent targets.
        self.bounty_fallback = timedelta(seconds=rules.verification.bounty_fallback_seconds)
        self.donation_lead = timedelta(seconds=rules.verification.donation_merits_lead_seconds)

    def feed(self, row: sqlite3.Row) -> None:
        try:
            ev = json.loads(row["payload"])
            moment = parse_timestamp(row["timestamp"])
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        at = iso_utc(moment)
        event = str(row["event"])
        event_id = int(row["event_id"])
        if event in ARRIVAL_EVENTS or event in (
            "SupercruiseEntry",
            "Docked",
            "Shutdown",
            "Died",
            "LoadGame",
            "GameModeChange",
        ):
            self.drop_site = None
        if event in pledge.EVENTS:
            self.merit_account = self.merit_accounts.observe(event, ev)
        if self.visit is not None:
            self.visit.last_event_at = at
            self.visit.last_event_id = event_id
        if event in pledge.EVENTS and event != "PowerplayMerits":
            reported = pledge.affiliation(event, ev)
            if reported is not None and (event != "LoadGame" or self.pledged_power is not None):
                self.pledged_power = reported
        self.watch.saw(event, ev, moment)
        if event in ARRIVAL_EVENTS:
            self._arrive(ev, event, row, at, moment, event_id)
        elif event in MINING_EVENTS:
            self._mining(ev, event, row, at, moment, event_id)
        elif event == "MarketSell":
            self._sale(ev, row, at, moment, event_id)
        elif event == "PowerplayMerits":
            self._merits(ev, moment, event_id, row["game_version"] if "game_version" in row.keys() else None)
        elif event == "Powerplay":
            self._merit_snapshot(ev)
        elif event == "GameModeChange":
            self.operation = str(ev.get("GameMode") or "") == "Operation"
        elif event == "CargoTransfer":
            self._transfer(ev, moment)
        elif event in HOLD_EVENTS:
            self._hold(ev, event, moment)
        elif event in VEHICLE_EVENTS:
            self._vehicle(ev, event, at)
        elif event in BODY_EVENTS:
            planet = event == "ApproachBody" and ev.get("BodyType") in (None, "Planet") and _text(ev.get("Body"))
            self.planet = (_int(ev.get("BodyID")), _text(ev.get("Body"))) if planet else None
        elif event in MERIT_SOURCES:
            if event == "CommitCrime" and not is_murder(ev):
                return  # voies de fait, amarrage sauvage, tapage : rien à payer, et la file des ventes reste
            if event == "ShipTargeted":
                self._scanned(ev)
            donation = None
            if event == "MissionCompleted":
                donation = self._mission(ev, row, at, moment, event_id)
            elif event == "Bounty":
                self._bounty(ev, row, at, moment, event_id)
            elif event in HANDIN_KINDS:
                self._handin(ev, event, row, at, moment, event_id)
            if donation is None:
                self.pending_sales.clear()
                self.open_quayside_sales.clear()
            else:
                self.pending_sales = [
                    (sale, sold_at)
                    for sale, sold_at in self.pending_sales
                    if self._same_dock(sale, donation) and moment - sold_at <= self.pairing
                ]
        elif event in SHIP_EVENTS:
            if event == "LoadGame":
                self.operation = False  # un chargement ramène toujours au jeu normal
                self.reloading = True
                self._suspend_sortie()
                self._loaded_srv = self.loaded_vehicle(ev)
                if self._loaded_srv:
                    return
            ship = ev.get("Ship")
            if isinstance(ship, str) and ship:
                changed = ship.lower() != self.ship
                if self._suspended_sortie and (
                    changed or (self.hull is not None and _int(ev.get("ShipID")) not in (None, self.hull))
                ):
                    self._suspended_sortie = None
                if changed:
                    self.tools = None  # vaisseau changé : l'outillage attend son Loadout
                self.ship = ship.lower()
                hull = _int(ev.get("ShipID"))
                if hull is not None:
                    self.hull = hull
                elif changed or self.hull is None:
                    self.hull = self.ship  # sans numéro, la clé du vaisseau
            modules = ev.get("Modules")
            if isinstance(modules, list):
                self.tools = mining_tool_signature(m.get("Item") for m in modules if isinstance(m, dict)) or None
            capacity = _int(ev.get("CargoCapacity"))
            if capacity is not None and capacity > 0:
                self.capacity = capacity
        elif event == "CommunityGoal":
            self._goals(ev, at)
        elif self.visit is not None:
            self._within_visit(self.visit, ev, event, at, moment)

    def loaded_vehicle(self, ev: dict[str, Any]) -> str | None:
        """A LoadGame written in the SRV identifies the ground vehicle instead of its carrying ship."""
        vehicle = str(ev.get("Ship") or "").strip().lower()
        previous = self.sortie or self._suspended_sortie
        if vehicle and (self.rules.rhino.mines(vehicle) or (previous and previous.vehicle == vehicle)):
            return vehicle
        return None

    def _suspend_sortie(self) -> None:
        if self.sortie is not None:
            if self.session is not None and self.session.vehicle:
                self.session.loop_time_known = False
            self._suspended_sortie, self.sortie = self.sortie, None
        self._loaded_srv = None
        self._loaded_srv_count = None

    def _clear_sortie(self) -> None:
        self.sortie = self._suspended_sortie = None
        self._loaded_srv = None
        self._loaded_srv_count = None

    def _within_visit(self, visit: Visit, ev: dict[str, Any], event: str, at: str, moment: datetime) -> None:
        if event == "Shutdown":
            self._suspend_sortie()
            self._close_session(at, "arrêt")
            self._close_visit(at)
        elif event == "Died":
            self._clear_sortie()
            self._close_session(at, "mort")
            self.quay_cargo.clear()  # la cale est perdue avec le vaisseau
            self.backlog_cargo.clear()
            self.paid_cargo.clear()
            self.refined_held.pop(self.hull, None)
        elif event == "FSSDiscoveryScan":
            if visit.honk_at is None:
                visit.honk_at = at
                visit.honk_progress = _float(ev.get("Progress"))
                visit.non_body_count = _int(ev.get("NonBodyCount"))
        elif event == "FSSAllBodiesFound":
            visit.all_bodies_at = visit.all_bodies_at or at
        elif event == "FSSSignalDiscovered":
            klass = classify_signal(
                ev.get("SignalName"), ev.get("SignalType"), ev.get("IsStation"), self.settings.stronghold_carrier_names
            )
            if klass == "stronghold_carrier":
                if visit.carrier_seen_at is None:
                    visit.carrier_seen_at = at
                    visit.carrier_name = _text(ev.get("SignalName"))
            elif klass and klass.startswith("res") and klass not in visit.res_classes:
                visit.res_classes.append(klass)
        elif event == "SupercruiseDestinationDrop":
            kind = ev.get("Type")
            # terrain courant : il vaut jusqu'au prochain drop ou au prochain saut, et c'est lui qui
            # explique le débit d'une chasse (un RES Danger n'a rien à voir avec un RES Pauvre)
            self.drop_site = DROP_SITE_CLASSES.get(str(kind)) if isinstance(kind, str) else None
            if isinstance(kind, str) and kind in RES_SIGNAL_CLASSES:
                klass = RES_SIGNAL_CLASSES[kind]
                threat = _int(ev.get("Threat"))
                self.pending_drop = (moment, klass, threat)
                visit.res_drops += 1
                drop = {"at": at, "res_class": klass, "threat": threat, "body_id": None, "body_name": None}
                visit.last_res_drop = drop
                visit.res_drop_list.append(drop)
        elif event == "SupercruiseExit":
            self._exit_supercruise(visit, ev, at, moment)
        elif event == "SupercruiseEntry":
            self._clear_sortie()
            self.resume = None
            self._close_session(at, "supercroisière")
        elif event == "Docked":
            self._clear_sortie()
            self.resume = None
            self._close_session(at, "amarrage")
            self.station = _station_of(ev)
            visit.docked.append({**self.station, "at": at})
        elif event == "Undocked":
            self.station = None

    def _exit_supercruise(self, visit: Visit, ev: dict[str, Any], at: str, moment: datetime) -> None:
        self.resume = None
        self._close_session(at, "sortie")
        if ev.get("BodyType") == "Planet":
            self.planet = (_int(ev.get("BodyID")), _text(ev.get("Body")))
        drop = self.pending_drop
        self.pending_drop = None
        res_class: str | None = None
        threat: int | None = None
        if drop is not None and moment - drop[0] <= DROP_EXIT_WINDOW:
            res_class, threat = drop[1], drop[2]
            if visit.last_res_drop is not None:
                visit.last_res_drop["body_id"] = _int(ev.get("BodyID"))
                visit.last_res_drop["body_name"] = _text(ev.get("Body"))
        if ev.get("BodyType") == "PlanetaryRing":
            self.session = Session(
                session_id=0,
                visit_id=visit.visit_id,
                system_address=visit.system_address,
                star_system=visit.star_system,
                body_id=_int(ev.get("BodyID")),
                body_name=_text(ev.get("Body")),
                res_class=res_class,
                threat=threat,
                started_at=at,
                ship=self.ship,
                tools=self.tools,
            )

    def finish(self) -> tuple[list[Visit], list[Session], list[Sale], list[dict[str, Any]]]:
        if self.session is not None:
            self._close_session(self.session.last_mining_at or self.session.started_at, "en cours")
        self._resolve_donations()  # la visite en cours : ses dons ont peut-être déjà leurs mérites
        return self.visits, self.sessions, self.sales, list(self.goals.values())

    def _goals(self, ev: dict[str, Any], at: str) -> None:
        """Objectifs communautaires listés par le jeu ; la dernière observation de chacun l'emporte."""
        for goal in ev.get("CurrentGoals") or []:
            if not isinstance(goal, dict):
                continue
            cgid = _int(goal.get("CGID"))
            if cgid is None:
                continue
            expiry = _text(goal.get("Expiry"))
            try:
                expiry_iso = iso_utc(parse_timestamp(expiry)) if expiry else None
            except ValueError:
                expiry_iso = None
            self.goals[cgid] = {
                "cgid": cgid,
                "title": _text(goal.get("Title")),
                "system_name": _text(goal.get("SystemName")),
                "market_name": _text(goal.get("MarketName")),
                "expiry": expiry_iso,
                "is_complete": int(goal.get("IsComplete") is True),
                "tier_reached": _text(goal.get("TierReached")),
                "observed_at": at,
            }

    # --- visites ------------------------------------------------------------------------------------

    def _open_visit(
        self, ev: dict[str, Any], event: str, row: sqlite3.Row, at: str, moment: datetime, event_id: int
    ) -> Visit:
        address = _int(ev.get("SystemAddress"))
        if address is None and row["system_address"] is not None:
            address = int(row["system_address"])
        owner = ev.get("SystemFaction")
        owner = owner.get("Name") if isinstance(owner, Mapping) else owner
        visit = Visit(
            visit_id=len(self.visits) + 1,
            system_address=address,
            star_system=_text(ev.get("StarSystem")) or _text(row["star_system"]),
            arrived_at=at,
            arrival_event=event,
            controlling_power=canonical_power(_text(ev.get("ControllingPower"))),
            powerplay_state=_text(ev.get("PowerplayState")),
            cycle_id=cycle_id(moment),
            first_event_id=event_id,
            last_event_id=event_id,
            last_event_at=at,
            system_faction=_text(owner),
            powers=present_powers(ev),
        )
        self.visits.append(visit)
        self.visit = visit
        return visit

    def _arrive(
        self, ev: dict[str, Any], event: str, row: sqlite3.Row, at: str, moment: datetime, event_id: int
    ) -> None:
        # When a reconnect interrupts mining, a new session at the same undocked position retains the site.
        session = self.session
        # A load outside the mining idle interval starts a new game session.
        reconnect = (
            self.reloading
            and event == "Location"
            and session is not None
            and session.last_mining_dt is not None
            and moment - session.last_mining_dt <= self.idle
        )
        self.reloading = False
        self.resume = None
        if (
            reconnect
            and session is not None
            and session.active
            and not session.vehicle
            and ev.get("Docked") is not True
            and session.system_address is not None
            and session.system_address == _int(ev.get("SystemAddress"))
        ):
            self.resume = (
                session.system_address,
                session.body_id,
                session.body_name,
                session.res_class,
                session.threat,
            )
        if session is not None and session.vehicle and event == "Location":
            session.loop_time_known = False
        self._close_session(at, "reconnexion" if reconnect else "saut")
        self._close_visit(at)
        self.planet = (_int(ev.get("BodyID")), _text(ev.get("Body"))) if ev.get("BodyType") == "Planet" else None
        visit = self._open_visit(ev, event, row, at, moment, event_id)
        self._locate_sortie(ev, event)
        self.pending_drop = None
        self.pending_sale = None
        self.pilots, self.agent_ranks = {}, {}  # les pilotes scannés ailleurs ne croiseront pas ici
        if ev.get("Docked") is True and _int(ev.get("MarketID")) is not None:
            self.station = _station_of(ev)
            visit.docked.append({**self.station, "at": at})

    def _locate_sortie(self, ev: dict[str, Any], event: str) -> None:
        previous = self.sortie or self._suspended_sortie
        vehicle, cargo = self._loaded_srv, self._loaded_srv_count
        self._clear_sortie()
        if event != "Location" or ev.get("InSRV") is not True or ev.get("Docked") is not False:
            return
        address = _int(ev.get("SystemAddress"))
        body_id, name = _int(ev.get("BodyID")), _text(ev.get("Body"))
        self.planet = body_id, name
        if previous and vehicle in (None, previous.vehicle) and previous.same_site(address, body_id, name):
            previous.segment_started_at = None
            self.sortie = previous
        else:
            self.sortie = Sortie(
                vehicle=vehicle or "srv",
                launched_at=None,
                capacity=self.rules.rhino.capacity(vehicle or ""),
                system_address=address,
                body_id=body_id,
                body_name=name,
                count=None,
            )
        if cargo is not None:
            self.sortie.observe_count(cargo)

    def _close_visit(self, at: str) -> None:
        if self.visit is not None:
            self.visit.left_at = at
        self._resolve_donations()
        self.visit = None
        self.station = None

    def _ensure_visit(self, row: sqlite3.Row, at: str, moment: datetime, event_id: int) -> Visit:
        if self.visit is not None:
            return self.visit
        return self._open_visit({}, "(contexte)", row, at, moment, event_id)

    def _activity(self, visit: Visit) -> str | None:
        power = self.settings.power if self.pledged_power is None else self.pledged_power
        if not power:
            return None
        return activity_for(
            visit.controlling_power, visit.powerplay_state, power, self.rules.hostile_states, visit.powers
        )

    def _advantage(self, moment: datetime) -> float:
        """L'avantage d'escadron sur les mérites qui valait à cet instant, là où tu es (`GameRules.merit_advantage`)."""
        faction = self.visit.system_faction if self.visit is not None else None
        return self.rules.merit_advantage(self.squadron, moment, system_faction=faction)

    # --- sessions de minage -------------------------------------------------------------------------

    def _close_session(self, at: str, reason: str, *, ended_at: str | None = None) -> None:
        """Clôt la session en cours, à sa dernière tonne ; `ended_at` : une sortie du véhicule s'achève à son retour à
        bord, le trajet jusqu'au vaisseau compris."""
        session = self.session
        if session is None:
            return
        self.session = None
        if not session.active:
            return
        session.ended_at = ended_at or session.last_mining_at or at
        session.end_reason = reason
        if session.vehicle:
            session.settle_rigs(self.rules.rhino)
        session.session_id = len(self.sessions) + 1
        self.sessions.append(session)

    def _mining(
        self, ev: dict[str, Any], event: str, row: sqlite3.Row, at: str, moment: datetime, event_id: int
    ) -> None:
        visit = self._ensure_visit(row, at, moment, event_id)
        sortie = self.sortie if event == "MiningRefined" else None
        session = self.session
        if sortie is not None and (session is None or session.vehicle is None):
            # le véhicule mine au sol : une session par sortie, depuis sa sortie, sur le corps où il est descendu
            self._close_session(at, "véhicule")
            sortie.segment_started_at = sortie.segment_started_at or at
            session = Session(
                session_id=0,
                visit_id=visit.visit_id,
                system_address=visit.system_address,
                star_system=visit.star_system,
                body_id=sortie.body_id,
                body_name=sortie.body_name,
                res_class=None,
                threat=None,
                started_at=sortie.segment_started_at,
                ship=self.ship,
                tools=sortie.vehicle,
                vehicle=sortie.vehicle,
                vehicle_launched_at=sortie.launched_at,
                loop_time_known=sortie.launched_at == sortie.segment_started_at,
            )
            self.session = session
        if (
            session is not None
            and session.vehicle is None
            and session.last_mining_dt is not None
            and moment - session.last_mining_dt > self.idle
        ):
            self._close_session(at, "inactivité")  # une sortie du véhicule, elle, ne s'achève qu'au retour à bord
            session = None
        if session is None:
            # reprise après une reconnexion, au même endroit : le site de la session coupée
            resumed = self.resume if self.resume is not None and self.resume[0] == visit.system_address else None
            self.resume = None
            session = Session(
                session_id=0,
                visit_id=visit.visit_id,
                system_address=visit.system_address,
                star_system=visit.star_system,
                body_id=resumed[1] if resumed else None,
                body_name=resumed[2] if resumed else None,
                res_class=resumed[3] if resumed else None,
                threat=resumed[4] if resumed else None,
                started_at=at,
                ship=self.ship,
                tools=self.tools,
            )
            self.session = session
        if event == "MiningRefined":
            if session.first_tonne_at is None:
                session.first_tonne_at = at
            session.last_tonne_at = at
            symbol = commodity_symbol(str(ev.get("Type") or ""))
            if symbol:
                session.refined[symbol] = session.refined.get(symbol, 0) + 1
                self.refined_from[(self.hull, symbol)] = session
                held = sortie.refined if sortie else self.refined_held.setdefault(self.hull, {})
                held[symbol] = held.get(symbol, 0) + 1
                ore = sortie.ore if sortie else self.ship_ore
                if sortie is None:
                    self.carrier_cargo.pop(symbol, None)
                if self.station is not None:
                    # sorti de la raffinerie à quai : cette tonne-là ne paiera aucun mérite
                    tally = ore.quay
                elif self._from_backlog(moment):
                    # rendue juste après une place libérée soute pleine : traitée en attendant, elle ne paiera pas
                    tally = ore.backlog
                else:
                    tally = ore.paid
                tally[symbol] = tally.get(symbol, 0) + 1
            if sortie is not None:
                # la soute du véhicule, pas celle du vaisseau : elle se vide au transfert ou au retour à bord
                if not sortie.full:
                    sortie.move(1)
                if self.rules.rhino.mines(sortie.vehicle):
                    session.collect(moment, self.rules.rhino)
                room = self.room_aboard()
                if room is not None and room <= 0 and session.hold_full_at is None:
                    session.hold_full_at = at
            else:
                self._add_to_hold(1)
        elif event == "ProspectedAsteroid":
            session.prospected += 1
            session.prospect_events.add(interpret_prospect(ev))
            material_list = ev.get("Materials")
            for material in material_list if isinstance(material_list, list) else ():
                if not isinstance(material, dict):
                    continue
                raw_name = material.get("Name")
                name = commodity_symbol(raw_name) if isinstance(raw_name, str) else ""
                try:
                    proportion = _float(material.get("Proportion"))
                except OverflowError:
                    proportion = None
                if not name or proportion is None or not math.isfinite(proportion) or not 0 <= proportion <= 100:
                    continue
                entry = session.prospect_summary.setdefault(name, {"count": 0, "max": 0.0, "sum": 0.0})
                entry["count"] += 1
                entry["max"] = max(entry["max"], round(proportion, 1))
                entry["sum"] = round(entry["sum"] + proportion, 1)
            core = _text(ev.get("MotherlodeMaterial"))
            if core:
                symbol = commodity_symbol(core)
                entry = session.prospect_summary.setdefault(symbol, {"count": 0, "max": 0.0, "sum": 0.0})
                entry["motherlode"] = int(entry.get("motherlode", 0)) + 1
        elif event == "LaunchDrone":
            self._free_space(1, moment)  # le drone quitte la soute
            kind = ev.get("Type")
            if kind == "Prospector":
                session.prospectors += 1
            elif kind == "Collection":
                session.collectors += 1
        session.last_mining_at = at
        session.last_mining_dt = moment

    # --- ventes et mérites --------------------------------------------------------------------------

    def _sale(self, ev: dict[str, Any], row: sqlite3.Row, at: str, moment: datetime, event_id: int) -> None:
        visit = self._ensure_visit(row, at, moment, event_id)
        commodity = commodity_symbol(str(ev.get("Type") or ""))
        if not commodity:
            return
        market_id = _int(ev.get("MarketID"))
        station = self.station if self.station and self.station.get("market_id") == market_id else None
        if station is None:
            station = next((d for d in reversed(visit.docked) if d.get("market_id") == market_id), None)
        avg_paid = _int(ev.get("AvgPricePaid"))
        sale = Sale(
            sale_id=len(self.sales) + 1,
            event_id=event_id,
            visit_id=visit.visit_id,
            sold_at=at,
            market_id=market_id,
            station_name=station.get("station_name") if station else None,
            station_type=station.get("station_type") if station else None,
            system_address=visit.system_address,
            star_system=visit.star_system,
            controlling_power=visit.controlling_power,
            powerplay_state=visit.powerplay_state,
            pp_activity=self._activity(visit),
            earning_power=self.pledged_power,
            commodity=commodity,
            tons=_int(ev.get("Count")) or 0,
            sell_price=_int(ev.get("SellPrice")),
            total_sale=_int(ev.get("TotalSale")),
            avg_price_paid=avg_paid,
            mined=False,
            from_carrier=commodity in self.carrier_cargo,
            dock_number=self._current_dock(visit, market_id),
        )
        # Only MiningRefined establishes that tonnes of this commodity in the ship's hold were mined.
        # A zero-cost acquisition can also be stolen or salvaged cargo.
        held = self.refined_held.setdefault(self.hull, {})
        refined_held = held.get(commodity, 0)
        if refined_held:
            held[commodity] = max(0, refined_held - sale.tons)
        # Eligible tonnes leave first. Dockside refinery residue can remain until the final lot is sold.
        paid = self.paid_cargo.get(commodity, 0)
        quay = self.quay_cargo.get(commodity, 0)
        backlog = self.backlog_cargo.get(commodity, 0)
        if self.station is not None and self.cargo_count is not None and self.cargo_count == sale.tons:
            # When the docked inventory shows that a sale emptied the hold, include all remaining ineligible tonnes.
            # Refinery output that never entered the hold cannot count towards the paid quantity.
            phantom = paid + quay + backlog - sale.tons
            if phantom > 0 and paid:
                paid = max(0, paid - phantom)
                self.paid_cargo[commodity] = paid
        taken = min(paid, sale.tons)
        if paid:
            self.paid_cargo[commodity] = paid - taken
        rest = sale.tons - taken
        if quay and rest:
            sale.quay_tons = min(quay, rest)
            self.quay_cargo[commodity] = quay - sale.quay_tons
        if backlog and rest - sale.quay_tons:
            # de même pour ce que la raffinerie a rendu après une place libérée soute pleine
            sale.backlog_tons = min(backlog, rest - sale.quay_tons)
            self.backlog_cargo[commodity] = backlog - sale.backlog_tons
        origin: Session | None = None
        for session in reversed(self.sessions):
            started = parse_timestamp(session.started_at)
            if moment - started > SALE_ATTRIBUTION_WINDOW:
                break
            if session.refined.get(commodity):
                origin = session
                break
        # Cargo transferred back from a carrier is absent from the ship's refined inventory. A matching mining
        # session can still identify the ore even when the sale earns no merits.
        sale.mined = refined_held > 0 or (sale.from_carrier and origin is not None)
        if sale.mined and origin is not None:
            sale.session_id = origin.session_id
            if origin.loop_time_known:
                sale.loop_s = int((moment - parse_timestamp(origin.started_at)).total_seconds())
        source = origin if origin is not None else self.refined_from.get((self.hull, commodity))
        if sale.mined and source is not None:
            sale.mined_system_address = source.system_address
            sale.mined_here = source.system_address == visit.system_address
        if sale.mined:
            sale.rule_expects = self._rule_expects(sale, origin)
            sale.expected_merits, sale.expected_focused = self.expectation(sale)
        elif self.resold_cheap(sale):
            sale.expected_merits, sale.expected_focused = self.expectation(sale)
        self.sales.append(sale)
        self.pending_sales.append((sale, moment))
        if sale.mined and sale.rule_expects == 0 and sale.dock_number is not None:
            self.open_quayside_sales.append((sale, moment))

    def _transfer(self, ev: dict[str, Any], moment: datetime) -> None:
        """Track transfers between a ship and carrier and delegate vehicle transfers during a sortie. Mark cargo
        returned from a carrier so that merit eligibility follows the loaded transfer rule. Outgoing transfers
        remove ineligible tonnes first. Fresh extraction clears the transfer marker.
        """
        transfers = ev.get("Transfers")
        if not isinstance(transfers, list):
            return
        if self.sortie is not None:
            self._vehicle_transfer(transfers, moment)
            return
        for item in transfers:
            if not isinstance(item, dict):
                continue
            commodity = commodity_symbol(str(item.get("Type") or ""))
            if not commodity:
                continue
            direction = str(item.get("Direction") or "")
            if direction == "toship":
                self.carrier_cargo[commodity] = moment
            elif direction == "tocarrier":
                self._drop(commodity, _int(item.get("Count")) or 0)

    def _vehicle_transfer(self, transfers: list[Any], moment: datetime) -> None:
        """Account for transfers between the deployed vehicle and its ship. Freeing space in a full vehicle hold
        can release waiting refinery output. The shared transfer direction alone does not identify a carrier.
        """
        sortie = self.sortie
        assert sortie is not None
        for item in transfers:
            if not isinstance(item, dict):
                continue
            count = _int(item.get("Count")) or 0
            commodity = commodity_symbol(str(item.get("Type") or ""))
            direction = str(item.get("Direction") or "")
            if count <= 0:
                continue
            if direction == "toship":
                if sortie.full:
                    self.freed_full.append([moment, count])
                sortie.move(-count)
                if commodity:
                    self._move_refined(sortie, commodity, count, to_ship=True)
                self._add_to_hold(count)
            elif direction == "tosrv":
                sortie.move(count)
                if commodity:
                    self._move_refined(sortie, commodity, count, to_ship=False)
                if self.cargo_count is not None:
                    self.cargo_count = max(0, self.cargo_count - count)

    def _move_refined(self, sortie: Sortie, symbol: str, count: int, *, to_ship: bool) -> None:
        ship = self.refined_held.setdefault(self.hull, {})
        source, destination = (sortie.refined, ship) if to_ship else (ship, sortie.refined)
        moved = min(count, source.get(symbol, 0))
        if moved <= 0:
            return
        source[symbol] -= moved
        destination[symbol] = destination.get(symbol, 0) + moved
        if to_ship:
            sortie.ore.move(symbol, moved, self.ship_ore)
            self.carrier_cargo.pop(symbol, None)
        else:
            self.ship_ore.move(symbol, moved, sortie.ore)

    def _vehicle(self, ev: dict[str, Any], event: str, at: str) -> None:
        """Sortie, retour à bord ou perte du véhicule planétaire (`[mining.rhino]`)."""
        sortie = self.sortie
        self._clear_sortie()
        if event == "LaunchSRV":
            vehicle = str(ev.get("SRVType") or "").strip().lower() or "srv"
            self._close_session(at, "véhicule")  # le vaisseau ne mine plus
            body_id, body_name = self.planet or (None, None)
            self.sortie = Sortie(
                vehicle=vehicle,
                launched_at=at,
                segment_started_at=at,
                system_address=self.visit.system_address if self.visit else None,
                capacity=self.rules.rhino.capacity(vehicle),
                body_id=body_id,
                body_name=body_name,
            )
            return
        if event == "DockSRV":
            self._close_session(at, "retour à bord", ended_at=at)
            if sortie is not None:
                for symbol, count in sortie.refined.items():
                    self._move_refined(sortie, symbol, count, to_ship=True)
                if sortie.count is None:
                    self.cargo_count = None
                else:
                    self._add_to_hold(sortie.count)
        else:  # SRVDestroyed : le véhicule et sa soute sont perdus
            self._close_session(at, "véhicule détruit")

    # --- soute ----------------------------------------------------------------------------------------

    def _hold(self, ev: dict[str, Any], event: str, moment: datetime) -> None:
        """Suit le contenu de la soute : total relevé par le jeu, cargaison larguée ou ramassée."""
        if event == "Cargo":
            count = _int(ev.get("Count"))
            if count is not None and count >= 0 and ev.get("Vessel") == "SRV":
                if self.sortie is not None:
                    self.sortie.observe_count(count)
                elif self.reloading:
                    self._loaded_srv_count = count
                return
            if count is None or ev.get("Vessel") not in (None, "Ship"):
                return
            if self.cargo_count is None or self.station is not None or abs(count - self.cargo_count) > 2:
                self.cargo_count = count
            if count == 0:
                # soute vide : rien de ce qui était compté n'y reste
                self.quay_cargo.clear()
                self.backlog_cargo.clear()
                self.paid_cargo.clear()
                self.refined_held.pop(self.hull, None)
            inventory = ev.get("Inventory")
            held = self.refined_held.get(self.hull)
            if isinstance(inventory, list) and held:
                # l'inventaire du jeu borne ce qui reste de minerai raffiné dans cette soute
                aboard: dict[str, int] = {}
                for item in inventory:
                    if isinstance(item, dict) and (symbol := commodity_symbol(str(item.get("Name") or ""))):
                        aboard[symbol] = aboard.get(symbol, 0) + (_int(item.get("Count")) or 0)
                for symbol in list(held):
                    held[symbol] = min(held[symbol], aboard.get(symbol, 0))
        elif event == "ColonisationContribution":
            for symbol, amount in construction_delivery(ev).items():
                self._free_space(amount, moment)
                self._drop(symbol, amount)
        elif event == "EjectCargo":
            count = _int(ev.get("Count")) or 0
            commodity = commodity_symbol(str(ev.get("Type") or ""))
            session = self.session
            if commodity and count > 0 and session is not None and session.refined.get(commodity):
                # du minerai que la session a raffiné, jeté : il ne sera pas vendu
                session.ejected[commodity] = session.ejected.get(commodity, 0) + count
            if self.sortie is not None:
                self._vehicle_eject(commodity, count, moment)
                return
            self._free_space(count, moment)
            if commodity:
                self._drop(commodity, count)
        elif event == "CollectCargo":
            if self.sortie is not None:
                self.sortie.move(1)
                return
            self._add_to_hold(1)

    def _vehicle_eject(self, commodity: str | None, count: int, moment: datetime) -> None:
        """Remove jettisoned cargo from the deployed vehicle. Ejecting cargo from a full hold also opens the
        refinery wait, as a transfer would.
        """
        sortie = self.sortie
        assert sortie is not None
        if count <= 0:
            return
        if sortie.full:
            self.freed_full.append([moment, count])
        sortie.move(-count)
        if commodity:
            sortie.refined[commodity] = max(0, sortie.refined.get(commodity, 0) - count)
            sortie.ore.move(commodity, count)

    def _hold_full(self) -> bool:
        return self.capacity is not None and self.cargo_count is not None and self.cargo_count >= self.capacity

    def room_aboard(self) -> int | None:
        """Pendant une sortie du véhicule : ce que la soute du vaisseau peut encore prendre de lui, sa soute à lui
        comptée (capacité du vaisseau, moins ce qu'il porte, moins ce que porte le véhicule) ; négatif, le véhicule
        porte plus que ce qui tiendra à bord et le reste sera largué pour s'amarrer (`[mining.rhino]
        dock_fits_ship_hold`). None hors sortie, sans la règle, ou quand la soute du vaisseau n'est pas connue."""
        sortie = self.sortie
        if sortie is None or not self.rules.rhino.dock_fits_ship_hold:
            return None
        if self.capacity is None or self.cargo_count is None or sortie.count is None:
            return None
        return self.capacity - self.cargo_count - sortie.count

    def _free_space(self, count: int, moment: datetime) -> None:
        """Une place se libère (drone lancé ou largué, cargaison larguée) ; soute pleine en vol, la raffinerie va
        aussitôt y vider ce qu'elle a traité en attendant."""
        if count <= 0:
            return
        if self.station is None and self._hold_full():
            self.freed_full.append([moment, count])
        if self.cargo_count is not None:
            self.cargo_count = max(0, self.cargo_count - count)

    def _add_to_hold(self, count: int) -> None:
        if self.cargo_count is None:
            return
        total = self.cargo_count + count
        self.cargo_count = min(total, self.capacity) if self.capacity else total

    def _from_backlog(self, moment: datetime) -> bool:
        """Cette tonne sort-elle de l'attente de la raffinerie ? Oui si elle suit de moins de
        `refinery_backlog_seconds` une place libérée soute pleine, dans la limite des places libérées.

        Mesuré sur tes boucles des 15-17 septembre 2026 : ces tonnes ne paient pas, et le journal ne dit pas quel
        fragment finit dans quel bac, d'où un compte approché de quelques tonnes par boucle.
        """
        window = self.rules.verification.refinery_backlog_seconds
        self.freed_full = [f for f in self.freed_full if f[1] > 0 and (moment - f[0]).total_seconds() <= window]
        if not self.freed_full:
            return False
        self.freed_full[0][1] -= 1
        return True

    def _drop(self, commodity: str, count: int) -> None:
        """Des tonnes quittent la soute sans être vendues : les tonnes sans mérite partent d'abord."""
        refined = self.refined_held.get(self.hull)
        if refined and refined.get(commodity):
            refined[commodity] = max(0, refined[commodity] - count)
        self.ship_ore.move(commodity, count)

    def _unpaid_tons(self, sale: Sale) -> int:
        """Tonnes de la vente rendues par la raffinerie sans droit aux mérites : à quai, ou après soute pleine."""
        rules = self.rules.mining_rules
        unpaid = 0
        if not rules.station_refined_keeps_merits:
            unpaid += sale.quay_tons
        if not rules.full_hold_refined_keeps_merits:
            unpaid += sale.backlog_tons
        return min(unpaid, sale.tons)

    def _rule_expects(self, sale: Sale, origin: Session | None) -> int | None:
        """Ce que la règle Powerplay prévoit pour cette vente de minerai : 1 des mérites, 0 aucun, None inconnu."""
        rules = self.rules.mining_rules
        if sale.from_carrier and not rules.carrier_transfer_keeps_merits:
            return 0  # repris dans la cale du porte-vaisseaux : mesuré à zéro mérite
        if sale.tons > 0 and self._unpaid_tons(sale) >= sale.tons:
            return 0  # tout le lot est sorti de la raffinerie à quai ou après soute pleine : mesuré à zéro mérite
        if sale.pp_activity in ("undermining", "reinforcement"):
            same = (
                rules.undermining_same_system if sale.pp_activity == "undermining" else rules.reinforcement_same_system
            )
            if not same:
                return 1
            return None if sale.mined_here is None else int(sale.mined_here)
        if sale.pp_activity == "acquisition":
            if origin is None:
                return None
            visits = [*self.visits, *([self.visit] if self.visit is not None else [])]
            source = next((v for v in visits if v.visit_id == origin.visit_id), None)
            if source is None or source.controlling_power is None or source.powerplay_state is None:
                return None
            own = canonical_power(source.controlling_power) == canonical_power(
                sale.earning_power or self.settings.power
            )
            if own and source.powerplay_state in rules.acquisition_source_states and not sale.mined_here:
                return 1  # la distance au système d'extraction se vérifie à l'affichage, avec les coordonnées
            return 0
        return None

    def _merits(self, ev: dict[str, Any], moment: datetime, event_id: int, game_version: str | None = None) -> None:
        """Apparie un `PowerplayMerits` à la vente en attente dont le montant l'explique le mieux.

        Le jeu émet les mérites de plusieurs ventes rapprochées dans un ordre qui n'est pas celui des ventes,
        et parfois un événement en double : on compare les mérites reçus à ce que la loi des règles seule paierait
        pour chaque vente en attente (`_law_merits`, bonus compris) et on retient la plus proche ; sans vente estimable,
        la plus ancienne. L'écart admis est large, car le jeu paie parfois moins de la moitié de la loi
        (`merits_pairing_ratio_low/high` du fichier de règles, mesurés sur tes ventes) : une bande étroite
        rejetait des mérites bien réels et la vente restait muette. Hors bande, rien n'est attribué.
        La comparaison se fait à la loi pleine, même pour un reliquat sorti à quai que la règle dit sans
        mérite : si le jeu le payait quand même, la vente le montrerait (« règle infirmée ») au lieu de se taire.
        Des mérites qu'aucune vente ne prend vont aux dons de crédits rendus juste avant, s'il y en a.
        """
        gained = self._real_merits(_int(ev.get("MeritsGained")), _int(ev.get("TotalMerits")), event_id)
        if gained > 0 and (reported := pledge.affiliation("PowerplayMerits", ev)):
            self.pledged_power = reported
        if gained <= 0 or self.operation:
            return  # en mode Opération, la base de première ligne paie un forfait qui n'est d'aucune activité
        advantage = self._advantage(moment)
        if self.watch.is_assignment(gained, moment, advantage, event_id):
            # A round award that exceeds the capacity of every plausible source in its window is a separate assignment.
            self._assignment(gained, moment, event_id)
            return
        quest = assignment_part(self.watch, self.parts.get(event_id), gained, moment, advantage, event_id)
        if quest:
            # Separate the itemized weekly assignment from a mixed payment and continue pairing the remainder.
            self._assignment(quest, moment, event_id)
            gained -= quest
        if self._pair_sale(gained, moment, event_id):
            return
        if self._pair_bounty(gained, moment, event_id):
            return
        if self.rules.power_kills.legacy_reward(iso_utc(moment), game_version) and self._silent_kill(
            gained, moment, event_id
        ):
            return
        # dans la foulée d'une remise ou d'un meurtre, les mérites sont les siens et ne sont jamais proposés aux dons :
        # ceux d'un don tombent dans la seconde de sa mission rendue, et une remise et un don ne se rendent pas à
        # trois secondes l'un de l'autre (revue du 26 septembre 2026)
        if not self._handin_merit(gained, moment, event_id):
            self._donation_merit(gained, moment, event_id)

    def _merit_snapshot(self, ev: dict[str, Any]) -> None:
        """Recale la ligne d'eau sur le relevé `Powerplay`, écrit par le jeu à chaque chargement.

        C'est le seul total qui fasse autorité : il rattrape ce que les doublons ont fait dériver et il suit
        une éventuelle baisse du compteur, qu'une ligne d'eau seule prendrait pour une rafale de doublons."""
        total = _int(ev.get("Merits"))
        if total is not None and total >= 0:
            self.merit_tops[self.merit_account] = total

    def _real_merits(self, gained: int | None, total: int | None, event_id: int) -> int:
        """Return the counter increase attributable to this PowerplayMerits event. Discard losing events in the
        precomputed sequence of counter races before capping the award at the observed increase. Accepting a
        duplicate would inflate the counter baseline and suppress later genuine payments.
        """
        if gained is None or gained <= 0:
            return 0
        if event_id in self.lost_races:
            return 0
        if total is None or total < gained:
            # sans total écrit, ou avec un total qui ne peut pas être vrai (on ne gagne pas plus qu'on n'a),
            # il n'y a rien à recouper : on croit le gain annoncé
            return gained
        top = max(total - gained, self.merit_tops.get(self.merit_account, total - gained))
        real = min(gained, max(0, total - top))
        self.merit_tops[self.merit_account] = max(top, total)
        return real

    def _pair_sale(self, gained: int, moment: datetime, event_id: int) -> bool:
        """Pair an award with a pending sale and return whether a sale claimed it. Purchased goods can earn merits
        outside the mined-sale range. Applying that range to them would let a later hand-in claim the award.
        """
        dock = len(self.visit.docked) if self.visit and self.station else None
        self.award_docks[event_id] = dock
        self.pending_sales = [
            (s, t)
            for s, t in self.pending_sales
            if moment - t <= self.pairing
            and (s.dock_number is None or s.dock_number == dock and self.visit and s.visit_id == self.visit.visit_id)
        ]
        self.open_quayside_sales = [
            (s, t) for s, t in self.open_quayside_sales if moment - t <= self.pairing and s.dock_number == dock
        ]
        verification = self.rules.verification
        competing_distance = math.inf
        for candidate, _ in self.open_quayside_sales:
            expected = self._law_merits(candidate)
            ratio = gained / expected if expected else None
            if (
                ratio is not None
                and not verification.merits_pairing_ratio_low <= ratio <= verification.merits_pairing_ratio_high
            ):
                continue
            self.sale_offers.setdefault(event_id, set()).add(candidate.sale_id)
            if (
                ratio
                and candidate.donation_overlap
                and any(self._competes(candidate, moment, d) for d in self.visit_donations)
            ):
                competing_distance = min(competing_distance, abs(math.log(ratio)))
        if not self.pending_sales:
            return False
        best: tuple[float, Sale, float] | None = None  # écart à la loi, vente, rapport observé
        for sale, _sold_at in self.pending_sales:
            if not sale.mined:
                continue  # la loi du minerai ne dit rien d'une marchandise achetée puis revendue
            expected = self._law_merits(sale)
            if not expected or gained <= 0:
                continue
            ratio = gained / float(expected)
            distance = abs(math.log(ratio))
            if best is None or distance < best[0]:
                best = (distance, sale, ratio)
        if best is None:
            sale = self.pending_sales[0][0]
        elif not verification.merits_pairing_ratio_low <= best[2] <= (verification.merits_pairing_ratio_high):
            return False
        else:
            sale = best[1]
        if (
            sale.rule_expects != 0
            and math.isfinite(competing_distance)
            and (best is None or competing_distance <= best[0])
        ):
            return False
        if self.pledged_power and sale.earning_power != self.pledged_power:
            sale.earning_power = self.pledged_power
            if self.visit is not None and self.visit.visit_id == sale.visit_id:
                sale.pp_activity = self._activity(self.visit)
                if sale.mined:
                    origin = self.sessions[sale.session_id - 1] if sale.session_id else None
                    sale.rule_expects = self._rule_expects(sale, origin)
        sale.merits = gained
        sale.merits_event_id = event_id
        if sale.mined and sale.rule_expects == 0 and sale.dock_number is not None:
            sale.payment_lookahead_until = moment + self.donation_lead
            self.checkable_sales.append((sale, moment, gained, event_id))
            if any(self._competes(sale, moment, d) for d in self.visit_donations):
                self._hold_sale_payment(sale)
        self.pending_sales = [(s, t) for s, t in self.pending_sales if s is not sale]
        return True

    # --- primes -----------------------------------------------------------------------------------------

    def _bounty(self, ev: dict[str, Any], row: sqlite3.Row, at: str, moment: datetime, event_id: int) -> None:
        """Retient un kill primé, avec le contexte Powerplay du système où il a eu lieu."""
        amount = _int(ev.get("TotalReward"))
        listed = ev.get("Rewards")
        rewards = tuple(
            reward
            for item in (listed if isinstance(listed, list) else [])
            if isinstance(item, dict) and (reward := _int(item.get("Reward")) or 0) > 0
        )
        if amount is None:  # vieux journaux : la somme des récompenses par faction tient lieu de total
            amount = sum(rewards)
        if not amount or amount <= 0:
            return
        if sum(rewards) != amount:
            rewards = (int(amount),)  # récompenses absentes ou qui ne font pas le total : une seule ligne attendue
        visit = self._ensure_visit(row, at, moment, event_id)
        pilot = _text(ev.get("PilotName_Localised")) or _text(ev.get("PilotName"))
        bounty = Bounty(
            bounty_id=len(self.bounties) + 1,
            event_id=event_id,
            visit_id=visit.visit_id,
            killed_at=at,
            moment=moment,
            system_address=visit.system_address,
            star_system=visit.star_system,
            controlling_power=visit.controlling_power,
            powerplay_state=visit.powerplay_state,
            pp_activity=self._activity(visit),
            victim_faction=_text(ev.get("VictimFaction")),
            victim_rank=self.pilots.get(pilot or "", (None, None))[1],
            target=_text(ev.get("Target_Localised")) or _text(ev.get("Target")),
            site=self.drop_site,
            amount=int(amount),
            rewards=rewards,
            unpaid=list(range(len(rewards))),
        )
        self.bounties.append(bounty)
        self.pending_bounties.append(bounty)

    def _pair_bounty(self, gained: int, moment: datetime, event_id: int) -> bool:
        """Pair an award with a pending bounty, grouping individual faction rewards by system and Powerplay effect.
        Prefer a reward matching the calibrated rounded payout, with the oldest first on a tie. Otherwise use
        the closest locally measured rate, or the oldest reward without a known rate. Unpaired bounties remain
        in the observed activity rate.
        """
        self.pending_bounties = [
            b
            for b in self.pending_bounties
            if moment - b.moment <= self.bounty_pairing and (b.merits is None or b.unpaid)
        ]
        if gained <= 0:
            return False
        rules = self.rules.verification
        # sans loi exacte, seules les primes de la fenêtre courte : agents, et rapport au taux déjà vu
        free = [b for b in self.pending_bounties if b.merits is None and moment - b.moment <= self.bounty_fallback]
        # un vaisseau engagé auprès d'une autre puissance ne suit pas la loi des primes : sa récompense en crédits
        # ne dit rien (100 à 162 138 cr), ses mérites suivent son rang (voir `_power_bounty`)
        agents = [b for b in free if str(canonical_power(b.victim_faction) or "") in self.rival_powers]
        chosen = self._power_bounty(agents, gained)
        if chosen is not None:
            chosen.merits, chosen.merits_event_id, chosen.unpaid = gained, event_id, []
            self._learn_unit(chosen)
            self.pending_bounties = [b for b in self.pending_bounties if b is not chosen]
            return True
        # le taux se lit avant l'avantage d'escadron, comme la loi : n = ceil(m ÷ (1 + avantage)) (D187)
        advantage = self._advantage(moment)
        base = max(1, int(merits_before_advantage(gained, advantage)))
        # Prefer a bounty whose effect-specific formula reproduces this integer merit award.
        for bounty in self.pending_bounties:
            # un agent de puissance ne suit pas la loi des primes, même abattu il y a plus de 6 s : sa récompense
            # pourrait tomber pile sur un gain qui n'est pas à lui
            if bounty in agents or str(canonical_power(bounty.victim_faction) or "") in self.rival_powers:
                continue
            for index in bounty.unpaid:
                reward = bounty.rewards[index]
                if gained in self._bounty_law(bounty, reward, advantage):
                    bounty.merits = (bounty.merits or 0) + gained
                    bounty.merits_event_id = bounty.merits_event_id or event_id
                    bounty.unpaid = [i for i in bounty.unpaid if i != index]
                    self._learn_rate(_rate_key(bounty), reward, base)
                    return True
        usable = [
            (b, b.amount / base)
            for b in free
            if b not in agents and rules.bounty_rate_min <= b.amount / base <= rules.bounty_rate_max
        ]
        if not usable:
            return False  # ces mérites viennent d'ailleurs (affectation, mission rendue, scan de la cible)
        reference = self._bounty_rate(_rate_key(usable[0][0]))
        if reference:
            chosen = min(usable, key=lambda pair: abs(math.log(pair[1] / reference)))[0]
        else:
            chosen = usable[0][0]
        chosen.merits, chosen.merits_event_id, chosen.unpaid = gained, event_id, []
        if len(chosen.rewards) == 1:
            self._learn_rate(_rate_key(chosen), chosen.amount, base)  # une ligne pour plusieurs factions ne dit rien
        self.pending_bounties = [b for b in self.pending_bounties if b is not chosen]
        return True

    def _learn_rate(self, key: tuple[int | None, str | None], reward: int, merits: int) -> None:
        """Retient le taux qu'une récompense payée révèle dans son système et son effet (`_rate_key`) : le rapport
        (pour le choix à défaut de loi exacte) et les bornes de R, récompense ÷ (n + 1) < R ≤ récompense ÷ n."""
        self.bounty_rates.setdefault(key, []).append(reward / merits)
        low, high = self.bounty_bounds.get(key, (0.0, math.inf))
        self.bounty_bounds[key] = (max(low, reward / (merits + 1)), min(high, reward / merits))

    def _bounty_law(self, bounty: Bounty, reward: int, advantage: float) -> set[int]:
        """Ce que la loi des primes paierait pour cette récompense : floor((1 + avantage) × floor(crédits ÷ R)), R étant
        le taux de l'effet du kill (`[powerplay.activities.bounty_hunting.rates]`, 2 604,5 cr par mérite en acquisition)
        ou celui que les primes déjà payées dans ce système et cet effet bornent ; vide sans taux connu."""
        activity = self.rules.activities.get("bounty_hunting")
        rates = [activity.rate_for(bounty.pp_activity) if activity is not None else None]
        low, high = self.bounty_bounds.get(_rate_key(bounty), (0.0, math.inf))
        if 0.0 < low < high < math.inf:
            rates.append((low + high) / 2.0)
        return {
            int(merits_with_advantage(math.floor(reward / rate + CONVERSION_EPSILON), advantage))
            for rate in rates
            if rate
        }

    def _power_bounty(self, agents: list[Bounty], gained: int) -> Bounty | None:
        """Return the latest matching power-agent kill. For known ranks, check the local unit against the
        configured range to distinguish a simultaneous scan payout. An unknown rank leaves the first available
        payout with the kill.
        """
        verification = self.rules.verification
        for bounty in reversed(agents):
            weight = self.rules.power_kills.weight(bounty.victim_rank)
            if weight is None:
                return bounty
            if verification.power_kill_unit_min <= gained / weight <= verification.power_kill_unit_max:
                return bounty
        return None

    def _learn_unit(self, kill: Bounty) -> None:
        """Retient l'unité qu'un agent abattu, au rang connu, révèle pour son système et pour son état."""
        weight = self.rules.power_kills.weight(kill.victim_rank)
        if weight is None or not kill.merits:
            return
        unit = kill.merits / weight
        self.power_units.setdefault(kill.system_address, []).append(unit)
        self.power_units_by_state.setdefault((kill.pp_activity, kill.powerplay_state), []).append(unit)

    def _power_unit(self, visit: Visit) -> float | None:
        """L'unité des agents ici : celle déjà vue dans ce système, sinon dans un système de même état."""
        seen = self.power_units.get(visit.system_address) or self.power_units_by_state.get(
            (self._activity(visit), visit.powerplay_state)
        )
        return median(seen) if seen else None

    def _silent_kill(self, gained: int, moment: datetime, event_id: int) -> bool:
        """Recognize a reinforcement kill recorded only through its merit award. Require in-flight context,
        separation from hand-ins, and a scanned rank whose weighted unit payout fits the award within the
        configured tolerance.
        """
        visit = self.visit
        if visit is None or self.station is not None or not self.agent_ranks:
            return False
        if self._activity(visit) != "reinforcement":
            return False  # chez l'ennemi, abattre un agent est un meurtre, et le journal l'écrit
        pending = self.pending_handin
        if pending is not None and pending.kind != "ship_scan" and moment - self.pending_merit_at <= self.handin_follow:
            return False  # un holo-écran, une livraison attendent leurs mérites
        unit = self._power_unit(visit)
        if unit is None:
            return False
        law, tolerance = self.rules.power_kills, self.rules.verification.silent_kill_tolerance
        match = next(
            (
                (rank, power)
                for rank, power in self.agent_ranks.items()
                if rank in law.measured_ranks and abs(gained / ((law.weight(rank) or 0) * unit) - 1.0) <= tolerance
            ),
            None,
        )
        if match is None:
            return False
        kill = Bounty(
            bounty_id=len(self.bounties) + 1,
            event_id=event_id,
            visit_id=visit.visit_id,
            killed_at=iso_utc(moment),
            moment=moment,
            system_address=visit.system_address,
            star_system=visit.star_system,
            controlling_power=visit.controlling_power,
            powerplay_state=visit.powerplay_state,
            pp_activity="reinforcement",
            victim_faction=match[1],
            victim_rank=match[0],
            target=None,
            site=self.drop_site,
            amount=0,
            merits=gained,
            merits_event_id=event_id,
        )
        self.bounties.append(kill)
        self._learn_unit(kill)
        return True

    def _bounty_rate(self, key: tuple[int | None, str | None]) -> float | None:
        """Taux déjà observé dans ce système et cet effet (médiane), ou None tant qu'aucune prime n'y est appariée."""
        seen = self.bounty_rates.get(key) or []
        return median(seen) if seen else None

    # --- remises (cartographie, exobiologie, sauvetage) -------------------------------------------------

    def _handin(
        self, ev: dict[str, Any], event: str, row: sqlite3.Row, at: str, moment: datetime, event_id: int
    ) -> None:
        """Pair a hand-in with awards in its matching window. Data sales can follow several per-system merit lines,
        while a salvage payment can follow delivery. Stop at the previous hand-in so a neighboring delivery
        cannot take the same award. Apply the hand-in's system eligibility.
        """
        if event == "CommitCrime" and not is_murder(ev):
            return  # les voies de fait, l'amarrage sauvage et le tapage ne paient rien
        if event == "PowerplayDeliver" and power_goods.delivery_symbol(ev.get("Type")):
            self.pending_handin = None
            self.loose_merits.clear()
            return
        kind = HANDIN_KINDS[event]
        credits, items, detail = _handin_value(ev, event)
        if credits <= 0 and kind not in SCAN_KINDS:
            return  # une remise sans valeur n'a rien payé ; un scan, lui, ne vaut aucun crédit
        visit = self._ensure_visit(row, at, moment, event_id)
        if event == "CommitCrime":
            kind, detail = self._murder(ev, visit, detail)
            game_version = row["game_version"] if "game_version" in row.keys() else None
            if kind == "power_kill" and not self.rules.power_kills.legacy_reward(at, game_version):
                return
        if event in DATA_SALES:
            # une vente de données reprend d'abord les lignes de sa rafale que le juge avait prises pour des
            # affectations (elle paie avant d'être écrite) : avant d'être numérotée, puisque ces affectations quittent
            # `handins`
            self._take_back(self.watch.reclaim())
        handin = Handin(
            handin_id=len(self.handins) + 1,
            event_id=event_id,
            visit_id=visit.visit_id,
            handed_at=at,
            moment=moment,
            system_address=visit.system_address,
            star_system=visit.star_system,
            controlling_power=visit.controlling_power,
            powerplay_state=visit.powerplay_state,
            pp_activity=self._activity(visit),
            kind=kind,
            detail=detail,
            items=items,
            credits=credits,
            ceiling=handin_ceiling(self.rules, event, ev),
        )
        # les mérites en attente ne comptent que s'ils sont arrivés APRÈS la remise précédente, et jamais au-delà de ce
        # qu'une remise de ce genre peut payer (`[verification.merit_ceilings]`) : le 18/08/2026 à Ehi, 3 200 mérites
        # tombés sept secondes avant un scan lui revenaient
        run = self._merit_run(moment)
        merits = sum(gain for _when, gain, _event in run)
        if merits and not self._within_ceiling(handin, merits):
            run, merits = [], 0
        if merits:
            handin.merits = merits
            handin.merit_events = [(event, gain) for _when, gain, event in run]
        self.loose_merits = []
        self.handins.append(handin)
        self.pending_handin = handin
        self.pending_merit_at = moment  # dernier mérite porté à cette remise : la rafale se suit de proche en proche
        self.last_handin_at = moment
        if kind in KILL_KINDS:
            self.pending_kill, self.pending_kill_at = handin, moment

    def _scanned(self, ev: Mapping[str, Any]) -> None:
        """Retient pour qui vole un pilote scanné jusqu'au bout, et à quel rang : sa mort le demandera."""
        name = _text(ev.get("PilotName_Localised")) or _text(ev.get("PilotName"))
        power, rank = canonical_power(_text(ev.get("Power"))), _text(ev.get("PilotRank"))
        if name:
            self.pilots[name] = (power, rank)
        if power in self.rival_powers and rank:
            self.agent_ranks[rank] = power

    def _murder(self, ev: Mapping[str, Any], visit: Visit, detail: str | None) -> tuple[str, str | None]:
        """Classify a murder as a rank-based power kill or a crime using victim identification and system control.
        An unidentified victim contributes only the crime component.
        """
        victim = _text(ev.get("Victim_Localised")) or _text(ev.get("Victim"))
        power, rank = self.pilots.get(victim or "", (None, None))
        if power and power in self.rival_powers and power == canonical_power(visit.controlling_power):
            return "power_kill", rank
        return "crime_kill", detail

    def _merit_run(self, moment: datetime) -> list[tuple[datetime, int, int]]:
        """Les mérites en attente qui forment une rafale continue jusqu'à `moment`.

        On remonte tant que deux événements se suivent de près, au lieu de couper à une durée fixe : une
        vente de cinquante systèmes paie pendant quarante secondes (un mérite par système), alors qu'une
        prime d'assignation tombe seule, loin de tout. Couper à quinze secondes de la remise perdait les
        trois quarts d'une grosse vente de données."""
        run: list[tuple[datetime, int, int]] = []
        previous = moment
        for when, gain, event in reversed(self.loose_merits):
            if previous - when > self.handin_lead:
                break
            run.append((when, gain, event))
            previous = when
        run.reverse()
        return run

    def _handin_merit(self, gained: int, moment: datetime, event_id: int) -> bool:
        """Assign unmatched merit gains to a recent hand-in or hold them for a following one. A hand-in can pay
        several awards in succession and some journal records arrive after their payout.
        """
        kill = self.pending_kill
        if kill is not None and moment - self.pending_kill_at <= self.bounty_fallback:
            kill.merits = (kill.merits or 0) + gained
            kill.merit_events.append((event_id, gained))
            self.pending_kill_at = moment
            return True
        self.loose_merits = self._merit_run(moment)
        pending = self.pending_handin
        if (
            pending is not None
            and moment - self.pending_merit_at <= self.handin_follow
            and self._within_ceiling(pending, (pending.merits or 0) + gained)
        ):
            pending.merits = (pending.merits or 0) + gained
            pending.merit_events.append((event_id, gained))
            self.pending_merit_at = moment
            return True
        self.loose_merits.append((moment, gained, event_id))
        return False

    def _within_ceiling(self, handin: Handin, merits: int) -> bool:
        """Une remise peut-elle payer autant ? Un scan, une liaison de données, un holo-écran se bornent à l'action, une
        livraison et un sauvetage à l'unité, un objet de sauvetage à son plafond s'il en a un (`handin_ceiling`) ; les
        autres, sans borne."""
        return merits <= handin.ceiling

    def _take_back(self, reclaimed: list[tuple[datetime, int, Any]]) -> None:
        """Rend aux mérites en attente les affectations qu'une vente de données reprend (`AssignmentWatch.reclaim`) :
        des lignes de sa rafale, écrites avant elle, que rien ne payait encore. Une affectation n'est reprise que si
        aucune remise n'est venue depuis (elle est encore en fin de `handins`) : la vente ne passe jamais par-dessus une
        autre remise."""
        for when, gained, event_id in reversed(reclaimed):
            last = self.handins[-1] if self.handins else None
            if last is None or last.kind != ASSIGNMENT_KIND or last.event_id != event_id:
                continue
            self.handins.pop()
            self.loose_merits.append((when, gained, int(event_id)))
        self.loose_merits.sort(key=lambda item: item[0])

    def _assignment(self, gained: int, moment: datetime, event_id: int) -> None:
        """Range une affectation : une remise sans événement de remise, ni activité, ni points (`ASSIGNMENT_KIND`), là
        où tu étais quand elle est tombée. Elle n'ouvre aucune fenêtre : les mérites qui suivent ne s'y ajoutent pas."""
        visit = self.visit
        self.handins.append(
            Handin(
                handin_id=len(self.handins) + 1,
                event_id=event_id,
                visit_id=visit.visit_id if visit is not None else None,
                handed_at=iso_utc(moment),
                moment=moment,
                system_address=visit.system_address if visit is not None else None,
                star_system=visit.star_system if visit is not None else None,
                controlling_power=visit.controlling_power if visit is not None else None,
                powerplay_state=visit.powerplay_state if visit is not None else None,
                pp_activity=None,
                kind=ASSIGNMENT_KIND,
                detail=None,
                items=None,
                credits=0,
                merits=gained,
                merit_events=[(event_id, gained)],
            )
        )

    def _give_back(self, claimed: set[int], visit_id: int) -> None:
        """Retire des remises de la visite, et de l'attente, les mérites qu'un don vient de reprendre."""
        if not claimed:
            return
        for handin in self.handins:
            if handin.visit_id != visit_id or not handin.merit_events or handin.kind == ASSIGNMENT_KIND:
                continue
            kept = [(event, gain) for event, gain in handin.merit_events if event not in claimed]
            if len(kept) != len(handin.merit_events):
                handin.merit_events = kept
                handin.merits = sum(gain for _event, gain in kept) or None
        self.loose_merits = [entry for entry in self.loose_merits if entry[2] not in claimed]

    # --- dons de crédits --------------------------------------------------------------------------------

    def _mission(
        self, ev: dict[str, Any], row: sqlite3.Row, at: str, moment: datetime, event_id: int
    ) -> Donation | None:
        """Retient une mission de don de crédits rendue (champ `Donated`), avec le contexte Powerplay du système."""
        amount = _int(ev.get("Donated"))
        if amount is None or amount <= 0:
            return None
        visit = self._ensure_visit(row, at, moment, event_id)
        donation = Donation(
            donation_id=len(self.donations) + 1,
            event_id=event_id,
            visit_id=visit.visit_id,
            completed_at=at,
            moment=moment,
            system_address=visit.system_address,
            star_system=visit.star_system,
            controlling_power=visit.controlling_power,
            powerplay_state=visit.powerplay_state,
            pp_activity=self._activity(visit),
            faction=_text(ev.get("Faction")),
            amount=amount,
            dock_number=self._current_dock(visit, (self.station or {}).get("market_id")),
        )
        self.donations.append(donation)
        self.visit_donations.append(donation)
        for sale, when, _gain, _event_id in self.checkable_sales:
            if self._competes(sale, when, donation):
                self._hold_sale_payment(sale)
        self.pending_handin = None  # ce qui arrive après un don rendu ne s'enchaîne plus à la remise d'avant
        return donation

    def _current_dock(self, visit: Visit, market_id: int | None) -> int | None:
        if market_id is None or not self.station or not visit.docked or self.station.get("market_id") != market_id:
            return None
        return len(visit.docked)

    @staticmethod
    def _same_dock(sale: Sale, donation: Donation) -> bool:
        return (
            sale.dock_number is not None
            and sale.dock_number == donation.dock_number
            and sale.visit_id == donation.visit_id
        )

    def _competes(self, sale: Sale, moment: datetime, donation: Donation) -> bool:
        return (
            self._same_dock(sale, donation)
            and donation.moment - self.donation_lead <= moment <= donation.moment + self.donation_window
        )

    @staticmethod
    def _hold_sale_payment(sale: Sale) -> None:
        sale.donation_overlap = True
        sale.merits = sale.merits_event_id = None

    def _donation_merit(self, gained: int, moment: datetime, event_id: int) -> None:
        """Garde les mérites de la visite qu'aucune vente n'a pris : le jeu écrit parfois ceux d'un don juste avant
        la mission rendue, la visite les résout donc tous ensemble à sa fin."""
        if gained > 0 and self.visit is not None:
            self.donation_merits.append((moment, gained, event_id))

    def _resolve_donations(self) -> None:
        """Resolve the awards of a visit after their counter increments and all nearby missions are known."""
        if self.visit_donations:
            claimed = self._match_visit_payments(self.visit_donations, self._payment_sales())
            self._give_back(claimed, self.visit_donations[0].visit_id)
        else:
            for sale, *_ in self.checkable_sales:
                sale.payment_lookahead_until = None
        self.visit_donations, self.donation_merits, self.checkable_sales = [], [], []
        self.open_quayside_sales, self.sale_offers, self.award_docks = [], {}, {}

    def _payment_sales(self) -> dict[int, Sale]:
        ids = {sid for sids in self.sale_offers.values() for sid in sids}
        ids.update(s.sale_id for s, *_ in self.checkable_sales)
        return {sid: self.sales[sid - 1] for sid in ids}

    def live_sale_rows(self, chosen: Sequence[Sale], now: datetime) -> list[dict[str, Any]]:
        """Project expired payment windows without consuming the live visit's evidence."""
        mature = {
            s.sale_id
            for s in chosen
            if s.donation_overlap
            and now > parse_timestamp(s.sold_at) + self.pairing + self.donation_lead
            and all(now > d.moment + self.donation_window for d in self.visit_donations if self._same_dock(s, d))
        }
        copies = {}
        if mature and self.visit_donations:
            copies = {sid: replace(s) for sid, s in self._payment_sales().items()}
            self._match_visit_payments([replace(d) for d in self.visit_donations], copies)
        return [(copies.get(s.sale_id, s) if s.sale_id in mature else s).live_row(now) for s in chosen]

    def _match_visit_payments(self, donations: list[Donation], sales: dict[int, Sale]) -> set[int]:
        pool = list(self.donation_merits)

        settled: set[int] = set()
        for original, when, gain, event_id in self.checkable_sales:
            sale = sales[original.sale_id]
            sale.payment_lookahead_until = None
            if any(self._competes(sale, when, d) for d in donations):
                pool.append((when, gain, event_id))
            else:
                settled.add(sale.sale_id)

        by_dock: dict[int | None, list[Donation]] = {}
        for d in donations:
            by_dock.setdefault(d.dock_number, []).append(d)
        claimed: set[int] = set()
        for dock, missions in by_dock.items():
            awards = [a for a in pool if self.award_docks.get(a[2]) == dock]
            possible = {event_id: self.sale_offers.get(event_id, set()) - settled for _, _, event_id in awards}
            disputed = {
                sid
                for when, _, event_id in awards
                if any(self._near_donation(d, when) for d in missions)
                for sid in possible[event_id]
            }
            for sid in disputed:
                self._hold_sale_payment(sales[sid])
            candidates = {i: possible[i] & disputed for i in possible}
            claimed.update(self._resolve_dock_payments(missions, awards, candidates, sales))
        return claimed

    def _near_donation(self, d: Donation, when: datetime) -> bool:
        return d.moment - self.donation_lead <= when <= d.moment + self.donation_window

    def _resolve_dock_payments(
        self,
        missions: list[Donation],
        awards: list[tuple[datetime, int, int]],
        candidates: dict[int, set[int]],
        sales: dict[int, Sale],
    ) -> set[int]:
        """Use each net award at most once. A sale and a donation have independent payment windows."""
        near = {i: [d for d in missions if self._near_donation(d, when)] for when, _, i in awards}
        exclusive = [a for a in awards if not near[a[2]]]
        sale_claims = self._assign_unique_sale_awards(exclusive, candidates, sales)
        paid_sales = {sid for i in sale_claims for sid in candidates[i]}
        available = [a for a in awards if near[a[2]]]
        independent = [a for a in available if not (candidates[a[2]] - paid_sales)]
        rates = dict.fromkeys(Fraction(gain, d.amount) for _, gain, i in available for d in near[i])
        if not any(candidates.values()):
            matches = max((self._match_donations(missions, available, rate) for rate in rates), key=len, default={})
            for d in missions:
                if d.donation_id in matches:
                    d.merits, d.merits_event_id = matches[d.donation_id]
            return {event_id for _, event_id in matches.values()}
        best = (0, 0)
        solutions = []
        for rate in rates:
            matches = self._match_donations(missions, available, rate)
            separate = self._match_donations(missions, independent, rate)
            if len(matches) == len(separate):
                matches = separate
            if not separate and len(matches) < 2:
                continue
            score = len(matches), len(separate)
            if score > best:
                best, solutions = score, []
            if score == best:
                solutions.append(matches)
        if not solutions:
            return sale_claims
        for d in missions:
            match = solutions[0].get(d.donation_id)
            if match and all(m.get(d.donation_id, (None, None))[0] == match[0] for m in solutions):
                d.merits, d.merits_event_id = match
        funded = {d.merits_event_id for d in missions if d.merits_event_id is not None}
        rates_by_amount = {d.amount: d.merits for d in missions if d.merits is not None}
        residual = [
            a
            for a in available
            if a[2] not in funded
            and all(d.amount in rates_by_amount and rates_by_amount[d.amount] != a[1] for d in near[a[2]])
        ]
        remaining = {i: sids - paid_sales for i, sids in candidates.items()}
        return sale_claims | funded | self._assign_unique_sale_awards(residual, remaining, sales)

    @staticmethod
    def _assign_unique_sale_awards(
        awards: list[tuple[datetime, int, int]], candidates: dict[int, set[int]], sales: dict[int, Sale]
    ) -> set[int]:
        """Record a sale payment only when both the lot and its separate award are unique."""
        by_sale: dict[int, list[tuple[int, int]]] = {}
        for _, gain, event_id in awards:
            for sid in candidates[event_id]:
                by_sale.setdefault(sid, []).append((gain, event_id))
        claimed = set()
        for sid, offers in by_sale.items():
            if len(offers) != 1:
                continue
            gain, event_id = offers[0]
            if len(candidates[event_id]) == 1:
                sale = sales[sid]
                sale.merits, sale.merits_event_id, sale.donation_overlap = gain, event_id, False
                claimed.add(event_id)
        return claimed

    def _match_donations(
        self, donations: list[Donation], merits: list[tuple[datetime, int, int]], rate: Fraction
    ) -> dict[int, tuple[int, int]]:
        """For each compatible amount pay the earliest open mission, once, before its window closes."""
        available: dict[int, deque[Donation]] = {}
        for d in sorted(donations, key=lambda d: d.moment):
            gain = d.amount * rate.numerator // rate.denominator
            available.setdefault(gain, deque()).append(d)
        matches = {}
        for when, gained, event_id in sorted(merits, key=lambda entry: entry[0]):
            group = available.get(gained)
            while group and group[0].moment + self.donation_window < when:
                group.popleft()
            if group and group[0].moment - self.donation_lead <= when:
                matches[group.popleft().donation_id] = gained, event_id
        return matches

    def set_law(self, law: SaleLawLike | None) -> None:
        """Pose la loi des mérites d'une vente et tes jours ciblés relevés, qu'elle porte (le suivi temps réel n'a pas
        d'autre source) ; None garde les jours déjà connus et revient à la loi seule."""
        self.law = law
        if law is not None:
            self.focus = dict(law.focus)
            squadron = getattr(law, "squadron", None)
            if squadron is not None:
                self.squadron = dict(squadron)  # l'escadron que la loi a lu : celui qui juge une affectation en direct

    def expectation(self, sale: Sale) -> tuple[float | None, float | None]:
        """Estimate the sale award under the historical Powerplay state, activity, vulnerability and squadron
        advantage. Apply the advantage after truncating the base award. Exclude ineligible refinery leftovers.
        Offer an alternative focus estimate for undermining when no focus was recorded for the day.
        """
        if not sale.mined:
            return self._flood_expectation(sale) if self.resold_cheap(sale) else (None, None)
        score_rules = self.rules.score
        if score_rules.merits_coefficient is None or not sale.total_sale:
            return None, None
        coefficient, penalty, advantage = float(score_rules.merits_coefficient), 1.0, 0.0
        if self.law is not None:
            terms = self.law.terms(sale.system_address, sale.powerplay_state, sale.pp_activity, sale.sold_at)
            if terms.coefficient is not None:
                coefficient = float(terms.coefficient)
            if terms.penalty.value is not None:
                penalty = float(terms.penalty.value)
            advantage = float(terms.advantage)
        # l'acquisition a sa loi mesurée (`[score.acquisition]`, 2 octobre 2026) : elle remplace la loi commune et son
        # bonus d'effet, sans pénalité ; la sape et le renforcement gardent la loi commune
        own = score_rules.effect_law(sale.pp_activity)
        if own is not None:
            coefficient, penalty = float(own), 1.0
        bonus, unread, factor = self._activity_terms(sale)
        if own is not None:
            bonus, unread = 0.0, 0.0  # la loi mesurée porte déjà le bonus de son effet
        paid = max(0, sale.tons - self._unpaid_tons(sale)) / sale.tons if sale.tons > 0 else 1.0
        # sans arrondi intermédiaire : le jeu ne tronque qu'à la fin, bonus et multiplicateurs compris
        raw = replace(score_rules, merits_rounding=0)
        law = _formula(raw, coefficient, float(sale.total_sale) * paid) * factor * penalty
        expected = self._settle(law * (1.0 + bonus), advantage)
        return expected, self._settle(law * (1.0 + bonus + unread), advantage) if unread else None

    def _settle(self, value: float, advantage: float) -> float:
        """Ce que le jeu paie d'un gain : tronqué à l'entier (`merits_rounding`), puis l'avantage d'escadron ajouté au
        nombre entier (d'où les deux troncatures)."""
        rounding = self.rules.score.merits_rounding
        if rounding == 1:
            return float(merits_with_advantage(math.floor(value + CONVERSION_EPSILON), advantage))
        if rounding and rounding > 1:
            value = round(value / rounding) * rounding
        return value * (1.0 + advantage)

    def resold_cheap(self, sale: Sale) -> bool:
        """Une revente au marché inondé dont la loi dit les mérites (D239) : une marchandise achetée (prix payé connu),
        jamais passée par un porte-vaisseaux, revendue `flood_price_max` cr/t au plus ailleurs qu'à un porte-vaisseaux,
        dans un système à déstabiliser, l'effet où la loi a été mesurée. En acquisition, le marché inondé ne paie que
        dans un système en conflit, ce que la vente ne dit pas : rien d'attendu."""
        ceiling = self.rules.verification.flood_price_max
        return (
            not sale.mined
            and not sale.from_carrier
            and (sale.avg_price_paid or 0) > 0
            and sale.tons > 0
            and 0 < (sale.total_sale or 0) <= sale.tons * ceiling
            and sale.system_address is not None
            and sale.station_type != "FleetCarrier"
            and sale.pp_activity == "undermining"
        )

    def _flood_expectation(self, sale: Sale) -> tuple[float | None, float | None]:
        """Estimate a flooded-market resale using the configured price law, effect, focus, vulnerability, ethos and
        system penalties. Truncate the base award before applying the squadron advantage. Also compute the
        eligible alternative for unrecorded focus.
        """
        rules = self.rules
        flood = rules.loops
        power = self.settings.power if sale.earning_power is None else sale.earning_power
        share = max(0.0, 1.0 - float(sale.total_sale or 0) / sale.tons / float(rules.verification.flood_price_max))
        penalty, advantage = 1.0, 0.0
        if self.law is not None:
            terms = self.law.terms(sale.system_address, sale.powerplay_state, sale.pp_activity, sale.sold_at)
            if terms.penalty.value is not None:
                penalty = float(terms.penalty.value)
            advantage = float(terms.advantage)
        bonus, unread, _ore = self._activity_terms(sale)
        # la loi porte le bonus de l'effet où elle a été mesurée et la vulnérabilité de la puissance qui y tenait le
        # système : ils s'en retirent, ceux de la revente s'y rendent
        measured = rules.vulnerability(flood.flood_law_power, FLOOD) if flood.flood_law_effect == "undermining" else 1.0
        factor = rules.vulnerability(sale.controlling_power, FLOOD) / measured
        factor *= rules.ethos(power, sale.pp_activity, FLOOD) / (1.0 + rules.bonus(power, flood.flood_law_effect))
        law = rules.verification.flood_merits_at_zero * share * sale.tons * factor * penalty
        expected = self._settle(law * (1.0 + bonus), advantage)
        return expected, self._settle(law * (1.0 + bonus + unread), advantage) if unread else None

    def _activity_terms(self, sale: Sale) -> tuple[float, float, float]:
        """Ce que l'activité de la vente ajoute à la loi : (bonus, bonus de la cible du jour resté hors compte,
        multiplicateur). Bonus : Undermining +15 %, ciblé +25 % de plus le jour relevé (`FocusRules.day`), renforcement
        -35 % ; multiplicateur : vulnérabilité de la puissance visée à la vente de minerai (Zemina Torval : ×1,5, en
        Undermining) et éthos de ta puissance (+50 % si elle favorise la vente de minerai pour cette activité). Le
        bonus ciblé reste hors compte quand aucun relevé ne dit ce jour-là : un jour relevé « non ciblé » l'exclut."""
        power = self.settings.power if sale.earning_power is None else sale.earning_power
        bonus, unread, factor = 0.0, 0.0, 1.0
        if sale.pp_activity == "undermining":
            bonus = self.rules.bonus(power, sale.pp_activity)
            focused = None
            if sale.system_address is not None:
                focused = repo.focus_for_power(
                    self.focus.get((int(sale.system_address), self.rules.focus.day(sale.sold_at))), power
                )
            if focused:
                bonus += self.rules.bonus(power, "focused_undermining")
            elif focused is None:
                unread = self.rules.bonus(power, "focused_undermining")
            factor = self.rules.vulnerability(sale.controlling_power)
        elif sale.pp_activity in ("reinforcement", "acquisition"):
            bonus = self.rules.bonus(power, sale.pp_activity)
        factor *= self.rules.ethos(power, sale.pp_activity)
        return bonus, unread, factor

    def _law_merits(self, sale: Sale) -> float | None:
        """Mérites de la loi du fichier de règles pour toute la vente, bonus de l'activité, vulnérabilité et éthos
        compris (`_activity_terms`), sans les pénalités du système ni l'avantage d'escadron : la référence de
        l'appariement, dont la bande de vraisemblance (`merits_pairing_ratio_low/high`) est mesurée par rapport à elle.
        Les mérites attendus d'une vente, eux, portent tout (`expectation`)."""
        score_rules = self.rules.score
        if score_rules.merits_coefficient is None or not sale.total_sale:
            return None
        bonus, _unread, factor = self._activity_terms(sale)
        # sans arrondi intermédiaire : le jeu ne tronque qu'à la fin, bonus et multiplicateurs compris
        raw = replace(score_rules, merits_rounding=0)
        own = score_rules.effect_law(sale.pp_activity)
        if own is not None:  # la loi mesurée de l'acquisition, bonus d'effet compris
            return _formula(raw, float(own), float(sale.total_sale)) * factor
        return _formula(raw, score_rules.merits_coefficient, float(sale.total_sale)) * (1.0 + bonus) * factor


def _formula(score_rules: Any, coefficient: float, amount: float) -> float:
    """Mérites d'une vente de ce montant selon la formule des règles (`score.merits_of_sale`)."""
    from emerit.score import merits_of_sale  # import local : le module score dépend de celui-ci

    return merits_of_sale(score_rules, coefficient, amount)


# --- reconstruction --------------------------------------------------------------------------------


def fingerprint(conn: sqlite3.Connection, settings: Settings, rules: GameRules) -> str:
    """Empreinte des entrées de la dérivation : événements présents et paramètres qui la gouvernent, dont ce qui fait
    les mérites attendus d'une vente (`Deriver.expectation`) sans passer par les journaux : les jours relevés ciblés
    (`system_focus`), tes relevés de pénalités et ton escadron. Un jour coché, confirmé ou refusé, un relevé saisi ou
    effacé, un avantage d'escadron changé doivent les refaire sans attendre un nouvel événement."""
    # Keep both SQLite fast paths. Combining MAX and COUNT in one aggregate
    # walks the whole journal inside the publication transaction.
    row = conn.execute(
        "SELECT COALESCE((SELECT MAX(event_id) FROM journal_events), 0), (SELECT COUNT(*) FROM journal_events)"
    ).fetchone()
    verification = rules.verification
    kills = rules.power_kills
    focus = repo.focus_decisions(conn, rules.focus)
    focused = sorted(f"{address}@{day}:{owner!r}" for (address, day), (seen, owner) in focus.items() if seen)
    # un jour relevé « non ciblé » ne change aucun mérite attendu, mais il retire l'indice « cible non relevée ? »
    cleared = sorted(f"{address}@{day}:{owner!r}" for (address, day), (seen, owner) in focus.items() if not seen)
    readings = sorted(
        f"{address}@{r['observed_at']}={r['ssp']}/{r['bfp']}/{r['powerplay_state']}"
        for address, rows in repo.penalty_readings(conn).items()
        for r in rows
    )
    squadron = sorted(f"{key}={value}" for key, value in repo.squadron_state(conn).items() if key != "name")
    parts = (
        DERIVE_VERSION,
        row[0],
        row[1],
        settings.power,
        verification.merits_pairing_seconds,
        verification.donation_merits_follow_seconds,
        verification.donation_merits_lead_seconds,
        verification.mining_idle_minutes,
        "/".join(settings.stronghold_carrier_names),
        # ce qui décide à quel kill vont des mérites : fenêtre, bande des unités, rangs reconnus
        verification.bounty_pairing_seconds,
        verification.bounty_fallback_seconds,
        verification.power_kill_unit_min,
        verification.power_kill_unit_max,
        verification.silent_kill_tolerance,
        ",".join(f"{rank}={weight}" for rank, weight in sorted(kills.rank_weights.items())),
        ",".join(kills.measured_ranks),
        # les jours ciblés, et l'heure qui fait le jour d'une vente
        rules.focus.change_hour_utc,
        hashlib.sha256(",".join(focused).encode()).hexdigest()[:16],
        # la loi des règles et la bande de vraisemblance : elles font les mérites attendus d'une vente et décident de
        # son appariement. Le 30/09/2026 la loi livrée change d'unité (0,3384 en Standard / Very High, 0,6768 au niveau
        # sans pénalité) : sans elles dans l'empreinte, les mérites attendus déjà écrits n'étaient pas refaits
        rules.score.merits_formula,
        rules.score.merits_coefficient,
        # la loi mesurée de l'acquisition (2 octobre 2026) : elle fait les mérites attendus de ces ventes ; celle du
        # marché inondé, ceux d'une revente (D239)
        rules.score.acquisition_coefficient,
        verification.flood_merits_at_zero,
        verification.flood_price_max,
        verification.merits_pairing_ratio_low,
        verification.merits_pairing_ratio_high,
        # ce qui fait une affectation et borne une remise (D195), et la loi des primes de chaque effet
        verification.assignment_step,
        verification.assignment_min,
        verification.assignment_max,
        ",".join(f"{key}={value:g}" for key, value in sorted(verification.merit_ceilings.items())),
        ",".join(
            f"{effect}={rate:g}"
            for activity in (rules.activities.get("bounty_hunting"),)
            if activity is not None
            for effect, rate in activity.effect_rates
        ),
        # ce qui fait les mérites attendus hors des journaux : jours relevés non ciblés, relevés de pénalités, escadron
        hashlib.sha256("|".join((",".join(cleared), ",".join(readings), ",".join(squadron))).encode()).hexdigest()[:16],
    )
    return "|".join(str(part) for part in parts)


@dataclass(slots=True)
class MeritHistory:
    """A power's readings and the boundaries across which a later line cannot undo an earlier payment."""

    rows: list[sqlite3.Row] = field(default_factory=list)
    break_before: set[int] = field(default_factory=set)

    def lost(self) -> frozenset[int]:
        return _account_losses(self.rows, self.break_before)

    def earnings(self) -> tuple[dict[int, int], dict[int, tuple[int, ...]]]:
        lost = self.lost()
        return _account_merits(self.rows, lost), _account_parts(self.rows, lost)


def counter_rows(rows: Sequence[sqlite3.Row]) -> list[MeritHistory]:
    """Group native readings by allegiance while preserving the original date of a delayed repeat."""
    accounts = pledge.MeritAccounts()
    groups: dict[int, MeritHistory] = {}
    ended: set[int] = set()
    for row in rows:
        event = str(row["event"])
        if event not in pledge.EVENTS:
            continue
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        prior = accounts.current
        account = accounts.observe(event, payload)
        if accounts.current != prior:
            ended.add(prior)
        if event in ("Powerplay", "PowerplayMerits"):
            if account not in groups:
                groups[account] = MeritHistory()
            history = groups[account]
            if account in ended:
                history.break_before.add(int(row["event_id"]))
                ended.remove(account)
            history.rows.append(row)
    return list(groups.values())


def real_merits(rows: Sequence[sqlite3.Row]) -> dict[int, int]:
    """Admit payments against their own counter and any later correction by that same power."""
    return {
        key: gain
        for history in counter_rows(rows)
        for key, gain in _account_merits(history.rows, history.lost()).items()
    }


def lost_races(rows: Sequence[sqlite3.Row]) -> frozenset[int]:
    """Identify native merit lines contradicted by the same allegiance's counter."""
    return frozenset(event_id for history in counter_rows(rows) for event_id in history.lost())


def merit_parts(rows: Sequence[sqlite3.Row], lost: frozenset[int] | None = None) -> dict[int, tuple[int, ...]]:
    """Return itemised gains belonging to a single counter at a single instant."""
    return {
        key: parts
        for history in counter_rows(rows)
        for key, parts in _account_parts(history.rows, lost if lost is not None else history.lost()).items()
    }


def _account_merits(rows: Sequence[sqlite3.Row], lost: frozenset[int]) -> dict[int, int]:
    """Ce que chaque `PowerplayMerits` ajoute vraiment au compteur du jeu, doublons écartés, par événement.

    Les deux garde-fous de la dérivation (`Deriver._real_merits`), pour qui compte des mérites sans dériver : les
    courses perdues (`lost_races`), puis le total déjà atteint. Mesuré le 27 septembre 2026 sur le cycle 2960 : le
    rapport de ton bilan additionnait les 54 lignes du cycle, dont 8 démenties par la suite du journal, et annonçait
    12 205 mérites quand le compteur du jeu en avait gagné 10 641. `rows` porte les relevés `Powerplay` et les
    `PowerplayMerits` dans l'ordre du journal, depuis le dernier relevé d'avant la période."""
    top: int | None = None
    real: dict[int, int] = {}
    for row in rows:
        event = str(row["event"])
        if event not in ("Powerplay", "PowerplayMerits"):
            continue
        try:
            ev = json.loads(row["payload"])
        except ValueError:
            continue
        if event == "Powerplay":
            total = _int(ev.get("Merits"))
            if total is not None and total >= 0:
                top = total
            continue
        event_id = int(row["event_id"])
        gained, total = _int(ev.get("MeritsGained")), _int(ev.get("TotalMerits"))
        if gained is None or gained <= 0 or event_id in lost:
            real[event_id] = 0
            continue
        if total is None or total < gained:
            real[event_id] = gained  # rien à recouper : on croit le gain annoncé
            continue
        if top is None or total - gained > top:
            top = total - gained
        real[event_id] = min(gained, max(0, total - top))
        top = max(top, total)
    return real


def _account_losses(rows: Sequence[sqlite3.Row], breaks: set[int] | None = None) -> frozenset[int]:
    """Identify merit gains contradicted by later running totals. Rewinding to an earlier total invalidates
    intervening gains. An authoritative Powerplay observation closes the segment and can invalidate a trailing
    overshoot.
    """
    lost: set[int] = set()
    lines: list[tuple[int, int, int]] = []  # (événement, gain, total) depuis le dernier relevé
    base: int | None = None  # total du dernier relevé
    for row in rows:
        if breaks and int(row["event_id"]) in breaks:
            lines = []
            base = None
        event = str(row["event"])
        if event not in ("Powerplay", "PowerplayMerits"):
            continue
        try:
            ev = json.loads(row["payload"])
        except ValueError:
            continue
        if event == "Powerplay":
            base = _int(ev.get("Merits"))
            lost.update(_overshoot(lines, lost, base))
            lines = []
            continue
        gained, total = _int(ev.get("MeritsGained")), _int(ev.get("TotalMerits"))
        if gained is None or total is None or gained <= 0 or total < gained:
            continue
        lost.update(_detached(lines, lost, total - gained, base))
        lines.append((int(row["event_id"]), gained, total))
    return frozenset(lost)


def _account_parts(rows: Sequence[sqlite3.Row], lost: frozenset[int]) -> dict[int, tuple[int, ...]]:
    """Recognize component awards when at least two discarded entries in the same second add exactly to the
    retained gain. Keep component order. A single duplicate does not identify components. An identifiable
    assignment can then be attributed separately.
    """
    lines: list[tuple[int, str, int]] = []  # (événement, instant, gain) des PowerplayMerits, dans l'ordre
    for row in rows:
        if str(row["event"]) != "PowerplayMerits":
            continue
        try:
            ev = json.loads(row["payload"])
        except ValueError:
            continue
        gained = _int(ev.get("MeritsGained"))
        moment = str(row["timestamp"] if "timestamp" in row.keys() else ev.get("timestamp") or "")
        lines.append((int(row["event_id"]), moment, gained if gained is not None and gained > 0 else 0))
    out: dict[int, tuple[int, ...]] = {}
    for index, (event_id, moment, gained) in enumerate(lines):
        if event_id in lost or gained <= 0:
            continue
        parts: list[int] = []
        for other, at, part in lines[index + 1 :]:
            if other not in lost or at != moment or part <= 0:
                break
            parts.append(part)
            if sum(parts) >= gained:
                break
        if len(parts) >= 2 and sum(parts) == gained:
            out[event_id] = tuple(parts)
    return out


def assignment_part(
    watch: AssignmentWatch,
    parts: Sequence[int] | None,
    gained: int,
    moment: datetime,
    advantage: float = 0.0,
    token: Any = None,
) -> int:
    """La part d'une ligne détaillée (`merit_parts`) qui est une quête hebdomadaire (`AssignmentWatch.is_assignment`),
    quand la ligne entière n'en est pas une ; 0 sinon. Le reste de la ligne suit son cours."""
    if not parts or len(parts) < 2 or sum(parts) != gained or watch.would_be(gained, moment, advantage):
        return 0
    for part in parts:
        if part < gained and watch.is_assignment(part, moment, advantage, token):
            return part
    return 0


def _detached(lines: Sequence[tuple[int, int, int]], lost: set[int], departure: int, base: int | None) -> set[int]:
    """Les lignes écrites après le total dont une nouvelle ligne repart : le serveur ne les a jamais comptées.

    Sans total connu à qui se raccrocher (ni ligne, ni relevé), rien n'est démenti : le compteur a pu avancer
    hors du journal, et on ne devine pas."""
    kept = [line for line in lines if line[0] not in lost]
    if not kept or kept[-1][2] <= departure:
        return set()  # la suite est continue, ou le compteur a avancé sans ligne
    for index in range(len(kept) - 1, -1, -1):
        if kept[index][2] == departure:
            return {line[0] for line in kept[index + 1 :]}
    return {line[0] for line in kept} if base == departure else set()


def _overshoot(lines: Sequence[tuple[int, int, int]], lost: set[int], merits: int | None) -> set[int]:
    """Identify trailing gains that are inconsistent with the next authoritative Powerplay total, including chains
    of duplicates with internally consistent running totals.
    """
    kept = [line for line in lines if line[0] not in lost]
    if merits is None or not kept:
        return set()
    excess = kept[-1][2] - merits
    out: set[int] = set()
    for event_id, gained, _total in reversed(kept):
        if excess <= 0 or gained > excess:
            break
        out.add(event_id)
        excess -= gained
    return out if excess == 0 else set()


class DerivationSnapshotChanged(RuntimeError):
    """The derivation inputs changed before a coherent result could be committed."""


_DERIVATION_ATTEMPTS = 2


def _data_version(conn: sqlite3.Connection) -> int:
    """Read SQLite's other-connection commit counter on the owned connection."""
    return int(conn.execute("PRAGMA data_version").fetchone()[0])


def _commit_owned(conn: sqlite3.Connection) -> None:
    """Commit once; an ambiguous outcome is propagated without retry."""
    try:
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _derivation_events(conn: sqlite3.Connection) -> sqlite3.Cursor:
    names = sorted(DERIVED_EVENTS)
    placeholders = ", ".join("?" for _ in names)
    return conn.execute(
        "SELECT event_id, timestamp, event, system_address, star_system, payload, file_id, line_no,"
        " CASE WHEN event IN ('PowerplayMerits','CommitCrime') THEN (SELECT game_version FROM journal_files"
        " WHERE journal_files.file_id=journal_events.file_id) END AS game_version FROM journal_events"
        f" WHERE event IN ({placeholders}) ORDER BY file_id, line_no",
        names,
    )


def _events_equal(conn: sqlite3.Connection, captured: Sequence[sqlite3.Row]) -> bool:
    sentinel = object()
    for old, current in zip_longest(captured, _derivation_events(conn), fillvalue=sentinel):
        if old is sentinel or current is sentinel or tuple(old) != tuple(current):
            return False
    return True


def _journal_inputs(conn: sqlite3.Connection) -> tuple | None:
    """Cover both the event rows and the file metadata used by _derivation_events."""
    revision = db.journal_snapshot_key(conn)
    if revision is None:
        return None
    versions = tuple(map(tuple, conn.execute("SELECT file_id, game_version FROM journal_files ORDER BY file_id")))
    return revision, versions


def _rebuild_once(conn: sqlite3.Connection, settings: Settings, rules: GameRules) -> dict[str, int]:
    """Reconstruit les tables dérivées à partir de `journal_events` ; renvoie les comptes.

    En deux temps : les ventes et leur appariement d'abord (la loi du fichier de règles seule, `Deriver._law_merits`),
    puis leurs mérites attendus, avec la loi ajustée sur ces ventes-là (`score.sale_law` : pénalités de chaque
    système, avantage d'escadron). L'appariement ne dépend donc jamais de ce que les ventes ont appris."""
    from emerit.score import sale_law  # import local : le module score dépend de celui-ci

    if conn.in_transaction:
        raise RuntimeError("Derivation requires an exclusively owned connection outside a transaction")
    changes = conn.total_changes
    captured_settings, captured_rules = deepcopy(settings), deepcopy(rules)
    # Pin a WAL read snapshot only. The journal writer can commit new rows
    # during this potentially long scan. Only publication reserves the writer.
    conn.execute("SAVEPOINT derivation_read")
    try:
        captured_inputs = _journal_inputs(conn)
        captured_fingerprint = fingerprint(conn, captured_settings, captured_rules)
        captured_rows = _derivation_events(conn).fetchall()
        captured_focus = repo.focus_decisions(conn, captured_rules.focus)
        captured_squadron = repo.squadron_state(conn)
        captured_penalties = repo.penalty_readings(conn)
        if conn.total_changes != changes or settings != captured_settings or rules != captured_rules:
            raise DerivationSnapshotChanged("Derived inputs changed during capture")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    _commit_owned(conn)
    rows = captured_rows
    # Admit the same dated sequence to every pass. Lexical ISO ordering reverses
    # whole seconds and fractions, and does not account for timezone offsets.
    dated: list[tuple[datetime, sqlite3.Row]] = []
    for row in rows:
        try:
            moment = parse_timestamp(row["timestamp"])
        except ValueError:
            continue
        dated.append((moment, row))
    dated.sort(key=lambda entry: entry[0])  # Equal instants retain native file/line order.
    rows = [row for _moment, row in dated]
    lost = lost_races(rows)
    deriver = Deriver(
        captured_settings,
        captured_rules,
        captured_focus,
        lost,
        captured_squadron,
        merit_parts(rows, lost),
    )
    for row in rows:
        deriver.feed(row)
    visits, sessions, sales, goals = deriver.finish()
    material = (
        [visit.as_row() for visit in visits],
        [session.as_row() for session in sessions],
        [sale.as_row() for sale in sales],
        goals,
        [donation.as_row() for donation in deriver.donations],
        [bounty.as_row() for bounty in deriver.bounties],
        [handin.as_row() for handin in deriver.handins],
    )
    conn.execute("BEGIN IMMEDIATE")
    try:
        if (
            conn.total_changes != changes
            or settings != captured_settings
            or rules != captured_rules
            or fingerprint(conn, captured_settings, captured_rules) != captured_fingerprint
            or (
                (captured_inputs is None or _journal_inputs(conn) != captured_inputs)
                and not _events_equal(conn, captured_rows)
            )
            or repo.focus_decisions(conn, rules.focus) != captured_focus
            or repo.squadron_state(conn) != captured_squadron
            or repo.penalty_readings(conn) != captured_penalties
            or conn.total_changes != changes
            or settings != captured_settings
            or rules != captured_rules
        ):
            raise DerivationSnapshotChanged("Derived inputs changed during reconstruction")
        repo.replace_derived(conn, *material)
        deriver.set_law(sale_law(conn, captured_rules, power=captured_settings.power))
        expected = [
            (*deriver.expectation(sale), sale.sale_id) for sale in sales if sale.mined or deriver.resold_cheap(sale)
        ]
        conn.executemany("UPDATE sales SET expected_merits = ?, expected_focused = ? WHERE sale_id = ?", expected)
        repo.set_meta(conn, META_KEY, captured_fingerprint)
        repo.set_meta(conn, QUAY_META_KEY, _json({k: v for k, v in deriver.quay_cargo.items() if v > 0}))
        repo.set_meta(conn, BACKLOG_META_KEY, _json({k: v for k, v in deriver.backlog_cargo.items() if v > 0}))
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    _commit_owned(conn)
    return {
        "visits": len(visits),
        "sessions": len(sessions),
        "sales": len(sales),
        "goals": len(goals),
        "donations": len(deriver.donations),
        "bounties": len(deriver.bounties),
        "handins": len(deriver.handins),
    }


def rebuild(conn: sqlite3.Connection, settings: Settings, rules: GameRules) -> dict[str, int]:
    """Rebuild retained observations, retrying a bounded input collision."""
    for attempt in range(_DERIVATION_ATTEMPTS):
        try:
            return _rebuild_once(conn, settings, rules)
        except DerivationSnapshotChanged:
            if attempt + 1 == _DERIVATION_ATTEMPTS:
                raise
    raise AssertionError("Unreachable derivation retry state")


def ensure_derived(conn: sqlite3.Connection, settings: Settings, rules: GameRules, *, force: bool = False) -> bool:
    """Reconstruit si de nouveaux événements sont arrivés ou si les paramètres ont changé ; True si reconstruit."""
    if conn.in_transaction:
        raise RuntimeError("Derivation requires an exclusively owned connection outside a transaction")
    if not force:
        for attempt in range(_DERIVATION_ATTEMPTS):
            changes = conn.total_changes
            captured_settings, captured_rules = deepcopy(settings), deepcopy(rules)
            conn.execute("BEGIN IMMEDIATE")
            try:
                previous = repo.get_meta(conn, META_KEY)
                current = fingerprint(conn, captured_settings, captured_rules)
                if conn.total_changes != changes or settings != captured_settings or rules != captured_rules:
                    raise DerivationSnapshotChanged("Derived inputs changed while checking freshness")
            except BaseException as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if isinstance(exc, DerivationSnapshotChanged) and attempt + 1 < _DERIVATION_ATTEMPTS:
                    continue
                raise
            _commit_owned(conn)
            if previous == current:
                return False
            break
    rebuild(conn, settings, rules)
    return True


# --- vérifications par système ---------------------------------------------------------------------


def carrier_verification(
    conn: sqlite3.Connection, address: int, rules: GameRules, now: datetime
) -> dict[str, Any] | None:
    """Dernière visite qui vérifie l'absence de carrier forteresse, avec sa validité au cycle courant."""
    verification = rules.verification
    current = cycle_id(now)
    rows = conn.execute(
        "SELECT arrived_at, honk_at, left_at, last_event_at, cycle_id FROM system_visits"
        " WHERE system_address = ? AND carrier_seen_at IS NULL ORDER BY arrived_at DESC",
        (address,),
    ).fetchall()
    for row in rows:
        start = row["honk_at"]
        if start is None and not verification.carrier_absence_requires_honk:
            start = row["arrived_at"]
        if start is None:
            continue
        end = row["left_at"] or row["last_event_at"]
        try:
            dwell = (parse_timestamp(end) - parse_timestamp(start)).total_seconds()
        except ValueError:
            continue
        if dwell < verification.carrier_absence_min_dwell_seconds:
            continue
        cycle = int(row["cycle_id"]) if row["cycle_id"] is not None else None
        return {
            "verified_at": start,
            "arrived_at": row["arrived_at"],
            "dwell_s": int(dwell),
            "cycle_id": cycle,
            "honk": row["honk_at"] is not None,
            "valid": cycle is not None and cycle > current - verification.carrier_absence_valid_cycles,
        }
    return None


def res_verification(conn: sqlite3.Connection, address: int, rules: GameRules, now: datetime) -> dict[str, Any] | None:
    """Dernier drop sur un RES du système, avec sa validité."""
    row = conn.execute(
        "SELECT last_res_drop FROM system_visits WHERE system_address = ? AND last_res_drop IS NOT NULL"
        " ORDER BY arrived_at DESC LIMIT 1",
        (address,),
    ).fetchone()
    if row is None:
        return None
    try:
        drop = json.loads(row[0])
    except ValueError:
        return None
    if not isinstance(drop, dict) or not isinstance(drop.get("at"), str):
        return None
    age_days = (now - parse_timestamp(drop["at"])).total_seconds() / 86400.0
    drop["age_days"] = round(age_days, 1)
    drop["valid"] = age_days <= rules.verification.res_drop_valid_days
    return drop


def res_drops(conn: sqlite3.Connection, address: int) -> list[dict[str, Any]]:
    """Tous tes drops sur des RES du système, le plus récent d'abord, un par anneau."""
    rows = conn.execute(
        "SELECT res_drop_list FROM system_visits WHERE system_address = ? AND res_drops > 0 ORDER BY arrived_at DESC",
        (address,),
    ).fetchall()
    by_ring: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            drops = json.loads(row[0])
        except ValueError:
            continue
        for drop in reversed(drops) if isinstance(drops, list) else []:
            if not isinstance(drop, dict):
                continue
            key = (drop.get("body_name") or "").strip().lower() or f"#{drop.get('at')}"
            by_ring.setdefault(key, drop)
    return list(by_ring.values())


def _unique_legacy_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate legacy prospect field")
        result[key] = value
    return result


def prospecting_with_coverage(
    conn: sqlite3.Connection, address: int
) -> list[tuple[str, int, dict[str, dict[str, float]], str, bool]]:
    """Historical numeric mentions and whether each legacy session was readable."""
    result: list[tuple[str, int, dict[str, dict[str, float]], str, bool]] = []
    rows = conn.execute(
        "SELECT body_name, prospected,"
        " CASE WHEN length(CAST(prospect_summary AS BLOB)) <= ? THEN prospect_summary END AS prospect_summary,"
        " started_at FROM mining_sessions"
        " WHERE system_address = ? AND prospected > 0 AND body_name IS NOT NULL",
        (PROSPECT_EVENT_MAX_BYTES, address),
    )
    for row in rows:
        count = row["prospected"]
        if type(count) is not int or not 0 < count <= MAX_EVENTS:
            continue
        covered = isinstance(row["prospect_summary"], str)
        try:
            summary = json.loads(row["prospect_summary"], object_pairs_hook=_unique_legacy_members) if covered else {}
        except (ValueError, TypeError, RecursionError):
            summary = {}
            covered = False
        if not isinstance(summary, dict):
            summary = {}
            covered = False
        materials: dict[str, dict[str, float]] = {}
        for commodity, stats in summary.items():
            if isinstance(stats, dict):
                if not {"count", "sum", "max"} <= stats.keys():
                    covered = False
                    continue
                try:
                    hits = stats.get("count", 0)
                    total_value, max_value = stats.get("sum", 0.0), stats.get("max", 0.0)
                    cores = stats.get("motherlode", 0)
                    if (
                        type(hits) is not int
                        or type(cores) is not int
                        or type(total_value) not in (int, float)
                        or type(max_value) not in (int, float)
                    ):
                        covered = False
                        continue
                    total, maximum = float(total_value), float(max_value)
                except (ValueError, TypeError, OverflowError):
                    covered = False
                    continue
                if (
                    not 0 <= hits <= MAX_EVENTS
                    or not 0 <= cores <= count
                    or not math.isfinite(total)
                    or not math.isfinite(maximum)
                    or not 0 <= total <= 100 * hits
                    or not 0 <= maximum <= 100
                    or (hits == 0 and (total != 0 or maximum != 0))
                ):
                    covered = False
                    continue
                materials[str(commodity)] = {"hits": hits, "sum": total, "max": maximum, "motherlode": cores}
            else:
                covered = False
        result.append((str(row["body_name"]), count, materials, str(row["started_at"] or ""), covered))
    return result


def prospecting(conn: sqlite3.Connection, address: int) -> list[tuple[str, int, dict[str, dict[str, float]], str]]:
    """Historical numeric mentions per session; ``hits`` counts entries, not distinct asteroids."""
    return [
        (ring, count, materials if covered else {}, started)
        for ring, count, materials, started, covered in prospecting_with_coverage(conn, address)
    ]


def prospecting_events(conn: sqlite3.Connection, address: int) -> list[tuple[str, int, ProspectAggregate | None]]:
    """Read bounded event evidence per session; unavailable or legacy is unknown."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(mining_sessions)")}
    document = (
        "CASE WHEN length(CAST(prospect_event_summary AS BLOB)) <= ? THEN prospect_event_summary END"
        if "prospect_event_summary" in columns
        else "NULL"
    )
    params: tuple[Any, ...] = (PROSPECT_EVENT_MAX_BYTES, address) if "prospect_event_summary" in columns else (address,)
    rows = conn.execute(
        "SELECT body_name, prospected, " + document + " AS event_evidence FROM mining_sessions"
        " WHERE system_address = ? AND prospected > 0 AND body_name IS NOT NULL",
        params,
    )
    result: list[tuple[str, int, ProspectAggregate | None]] = []
    for row in rows:
        count = row["prospected"]
        aggregate = (
            prospect_aggregate_from_json(
                row["event_evidence"], expected_events=count, max_bytes=PROSPECT_EVENT_MAX_BYTES
            )
            if type(count) is int and 0 < count <= MAX_EVENTS
            else None
        )
        result.append((str(row["body_name"]), count, aggregate))
    return result


def res_prospecting(conn: sqlite3.Connection, address: int) -> list[dict[str, Any]]:
    """Sessions de minage du système ouvertes par un drop sur un RES, avec leurs prospections.

    Une session ne porte un niveau de RES que si le jeu a nommé le site juste avant la sortie de
    supercroisière : c'est le seul événement qui lie un RES à un anneau, donc le seul point d'où mesurer la
    teneur du RES lui-même.
    """
    out: list[dict[str, Any]] = []
    columns = {row[1] for row in conn.execute("PRAGMA table_info(mining_sessions)")}
    document = (
        "CASE WHEN length(CAST(prospect_event_summary AS BLOB)) <= ? THEN prospect_event_summary END"
        if "prospect_event_summary" in columns
        else "NULL"
    )
    params: tuple[Any, ...] = (PROSPECT_EVENT_MAX_BYTES, address) if "prospect_event_summary" in columns else (address,)
    for row in conn.execute(
        "SELECT body_name, res_class, prospected, " + document + " AS event_evidence FROM mining_sessions"
        " WHERE system_address = ? AND body_name IS NOT NULL AND res_class IS NOT NULL AND prospected > 0",
        params,
    ):
        count = row["prospected"]
        aggregate = (
            prospect_aggregate_from_json(
                row["event_evidence"], expected_events=count, max_bytes=PROSPECT_EVENT_MAX_BYTES
            )
            if type(count) is int and 0 < count <= MAX_EVENTS
            else None
        )
        covered = (
            {
                commodity: item.positive_events
                for commodity, item in aggregate.materials.items()
                if aggregate.presence(commodity) is not None
            }
            if aggregate is not None
            else {}
        )
        out.append(
            {
                "ring": str(row["body_name"]),
                "res_class": str(row["res_class"]),
                "asteroids": count if type(count) is int and 0 < count <= MAX_EVENTS else 0,
                "hits": covered,
                "covered": tuple(covered),
            }
        )
    return out


# --- synthèses -------------------------------------------------------------------------------------


@dataclass(slots=True)
class TrialSummary:
    sessions: int = 0
    tons: int = 0
    mining_seconds: int = 0
    refined: dict[str, int] = field(default_factory=dict)
    # composition des `recent` dernières sessions (le panier du site, ta façon de raffiner d'aujourd'hui)
    recent_refined: dict[str, int] = field(default_factory=dict)
    recent_sessions: int = 0
    sales: int = 0
    sold_tons: int = 0
    paired_sales: int = 0
    merits: int = 0
    merits_tons: int = 0
    loops: int = 0
    loop_seconds: int = 0
    loop_merits: int = 0
    last_session_at: str | None = None
    last_sale_at: str | None = None
    best_sale: dict[str, Any] | None = None
    # ce que tu as vendu ici, marchandise par marchandise : tonnes, crédits, mérites, ventes
    sold_by: dict[str, dict[str, float]] = field(default_factory=dict)
    # mérites attendus des ventes appariées, pénalités du système, cible du jour relevée et avantage d'escadron
    # compris (`Deriver.expectation`) : leur rapport aux mérites reçus contrôle tes ventes, il ne dit plus un rendement
    expected_merits: float = 0.0
    # mérites de chaque vente appariée : le jeu convertit chaque événement séparément en points de sape ; et l'instant
    # de chacune, qui dit si l'avantage d'escadron ou la cible du jour la majoraient (`contribution.Boosts`)
    merit_values: list[int] = field(default_factory=list)
    merit_moments: list[str] = field(default_factory=list)
    # mérites reçus des seules ventes appariées qui ont des mérites attendus (le numérateur de `control_ratio`)
    expected_paid: int = 0
    # tonnes vendues sans droit aux mérites, par cause : sorties à quai, rendues après soute pleine, reprises du
    # carrier (ce que ta façon de miner coûte, séparé de ce que le système paie)
    quay_tons: int = 0
    backlog_tons: int = 0
    carrier_tons: int = 0
    # tes sorties mesurées du Rhino (`[mining.rhino]`) : leurs tonnes et leurs secondes × foreuses, d'où le débit d'une
    # foreuse ; les essais n'y sont pas
    vehicle_sessions: int = 0
    vehicle_seconds: int = 0
    rig_tons: int = 0
    rig_seconds: int = 0
    # les mêmes sorties en trois temps (installation, travail, retour à bord), celles qui visaient la marchandise
    # quand elle est dite : le débit au travail d'une foreuse et tes foreuses à la dernière (`RhinoWork`, D217)
    rhino: RhinoWork | None = None

    # Whole-sortie rate over rig-hours for the sorties admitted by the commodity filter.
    sortie_rate_per_rig: float | None = None
    # Source identifiers for direct scoring of a historical, unfiltered summary.
    session_ids: set[int] | None = field(default=None, kw_only=True, repr=False, compare=False)
    sale_ids: set[int] | None = field(default=None, kw_only=True, repr=False, compare=False)

    @property
    def tons_per_hour(self) -> float | None:
        return tons_per_hour(self.tons, self.mining_seconds)

    @property
    def rig_tons_per_hour(self) -> float | None:
        """Le débit d'une foreuse du Rhino sur tes sorties mesurées (tonnes ÷ heures × foreuses), None sans elles."""
        return tons_per_hour(self.rig_tons, self.rig_seconds)

    @property
    def rigs(self) -> int | None:
        """Tes foreuses d'ordinaire, pondérées par la durée de chaque sortie ; None sans sortie mesurée."""
        return round(self.rig_seconds / self.vehicle_seconds) if self.vehicle_seconds > 0 else None

    @property
    def merits_per_ton(self) -> float | None:
        return round(self.merits / self.merits_tons, 2) if self.merits_tons > 0 else None

    @property
    def merits_per_hour(self) -> float | None:
        if self.loop_seconds < 60:
            return None
        return round(self.loop_merits / (self.loop_seconds / 3600.0), 1)

    @property
    def control_ratio(self) -> float | None:
        """Compare the merits received from matched sales with the expected awards. System penalties are already
        included in the prediction. The resulting ratio can help identify unobserved modifiers.
        """
        if self.expected_merits <= 0 or not self.expected_paid:
            return None
        return round(self.expected_paid / self.expected_merits, 3)

    @property
    def merits_per_hour_mining(self) -> float | None:
        """Mérites par heure passée à miner, trajet et vente exclus : ce que vaut le gisement.

        Le taux de boucle dit ce qu'une heure de jeu rapporte ; celui-ci sépare le gisement de ce qui
        a plombé la boucle (trajet, prospection difficile, drones à refaire).
        """
        rate, per_ton = self.tons_per_hour, self.merits_per_ton
        return round(rate * per_ton, 1) if rate and per_ton else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "tons": self.tons,
            "mining_seconds": self.mining_seconds,
            "refined": self.refined,
            "tons_per_hour": self.tons_per_hour,
            "sales": self.sales,
            "sold_tons": self.sold_tons,
            "paired_sales": self.paired_sales,
            "merits": self.merits,
            "merits_tons": self.merits_tons,
            "merits_per_ton": self.merits_per_ton,
            "merits_per_hour_mining": self.merits_per_hour_mining,
            "sold_by": {k: dict(v) for k, v in self.sold_by.items()},
            "expected_merits": self.expected_merits,
            "expected_paid": self.expected_paid,
            "merit_values": list(self.merit_values),
            "merit_moments": list(self.merit_moments),
            "quay_tons": self.quay_tons,
            "backlog_tons": self.backlog_tons,
            "carrier_tons": self.carrier_tons,
            "vehicle_sessions": self.vehicle_sessions,
            "rig_tons_per_hour": self.rig_tons_per_hour,
            "rigs": self.rigs,
            "control_ratio": self.control_ratio,
            "loops": self.loops,
            "loop_seconds": self.loop_seconds,
            "merits_per_hour": self.merits_per_hour,
            "last_session_at": self.last_session_at,
            "last_sale_at": self.last_sale_at,
            "best_sale": self.best_sale,
        }


def body_sale_ids(conn: sqlite3.Connection) -> set[int]:
    """Sales paid from a single body's possible stock. A mixed lot stays at system level."""
    sales = mining_attribution.single_origin_sales(
        conn,
        lambda row: (row["system_address"], str(row["body_name"] or "").strip().casefold(), bool(row["vehicle"])),
        lambda owner: bool(owner[1] and owner[2]),
    )
    return set(sales)


def summarize(
    conn: sqlite3.Connection,
    address: int | None,
    *,
    activity: str | None = None,
    recent: int | None = None,
    commodity: str | None = None,
    vehicle: bool | None = None,
    body_name: str | None = None,
    body_payments: set[int] | None = None,
    method_history: mining_attribution.MethodHistory | None = None,
    include_sales: bool = True,
    since: str | None = None,
) -> TrialSummary:
    """Summarize mining sessions and non-carrier sales. Filter recent cargo composition by the main refined
    commodity, vehicle, body and start time when supplied. Body-level sales must link back to those sessions.
    Exclude Rhino trials below the minimum collection count.
    """
    summary = TrialSummary()
    compositions: list[tuple[str, dict[str, int]]] = []
    loops: dict[str, list[int]] = {}  # une boucle par session de minage : durée jusqu'à la dernière vente, mérites
    where: list[str] = []
    params: list[Any] = []
    if address is not None:
        where.append("system_address = ?")
        params.append(address)
    session_where = [*where]
    session_params = list(params)
    if body_name is not None:
        session_where.append("body_name = ? COLLATE NOCASE")
        session_params.append(body_name)
    if since is not None:
        session_where.append("started_at >= ?")
        session_params.append(since)
    if vehicle is not None:
        session_where.append("vehicle IS NOT NULL" if vehicle else "vehicle IS NULL")
    clause = (" WHERE " + " AND ".join(session_where)) if session_where else ""
    work_rows: list[sqlite3.Row] = []
    measured_sorties: set[str] = set()
    for row in repo.mining_session_timings(conn, clause, session_params):
        if method_history is not None and row["session_id"] not in method_history.session_ids:
            continue
        if row["tons"] <= 0:
            continue
        if row["vehicle"] and row["rigs"]:
            # le débit d'une foreuse : de quoi extrapoler à N foreuses (`rig_projection`)
            summary.rig_tons += int(row["tons"])
            summary.rig_seconds += int(row["duration_s"]) * int(row["rigs"])
            summary.vehicle_seconds += int(row["duration_s"])
            measured_sorties.add(row["vehicle_launched_at"] or row["started_at"])
        composition = {str(k): int(v) for k, v in json.loads(row["refined"]).items()}
        if commodity is not None and (not composition or composition.get(commodity, 0) < max(composition.values())):
            continue
        if row["vehicle"]:
            work_rows.append(row)
            if row["rigs"] is None:
                continue
        if summary.session_ids is None:
            summary.session_ids = set()
        summary.session_ids.add(row["session_id"])
        summary.sessions += 1
        summary.tons += int(row["tons"])
        summary.mining_seconds += int(row["duration_s"])
        compositions.append((str(row["started_at"] or ""), composition))
        for name, count in composition.items():
            summary.refined[name] = summary.refined.get(name, 0) + int(count)
        if summary.last_session_at is None or row["started_at"] > summary.last_session_at:
            summary.last_session_at = row["started_at"]
    summary.vehicle_sessions = len(measured_sorties)
    summary.rhino = rhino_work(work_rows)
    if work_rows:
        summary.sortie_rate_per_rig = whole_sortie_rate_per_rig(work_rows)
    if recent:
        compositions.sort(key=lambda item: item[0], reverse=True)
        for _started, composition in compositions[:recent]:
            for name, count in composition.items():
                summary.recent_refined[name] = summary.recent_refined.get(name, 0) + count
        summary.recent_sessions = min(recent, len(compositions))
    if not include_sales:
        return summary
    sale_where = [*where, "mined = 1", "(station_type IS NULL OR station_type != 'FleetCarrier')"]
    sale_params = list(params)
    if body_name is not None:
        # The legacy link is the last session that refined the mineral. A mixed
        # or oversold lot is still a system sale, with no established body payment.
        # A payment attributed to a body must follow the same ownership checks as its extraction.
        admitted, owners = repo.ground_evidence_filter(conn, sessions=True)
        sale_where.append(
            f"session_id IN (SELECT session_id FROM mining_sessions{clause} AND (vehicle IS NULL OR ({admitted})))"
        )
        sale_params.extend((*session_params, *owners))
        if body_payments is None:
            body_payments = body_sale_ids(conn)
    if activity is not None:
        sale_where.append("pp_activity = ?")
        sale_params.append(activity)
    if commodity is not None:
        sale_where.append("commodity = ?")
        sale_params.append(commodity)
    if since is not None:
        sale_where.append("sold_at >= ?")
        sale_params.append(since)
    for row in conn.execute(f"SELECT * FROM sales WHERE {' AND '.join(sale_where)}", sale_params):
        if method_history is not None and (
            not summary.session_ids
            or row["session_id"] not in summary.session_ids
            or row["sale_id"] not in method_history.sale_ids
        ):
            continue
        if body_name is not None and row["sale_id"] not in body_payments:
            continue
        if summary.sale_ids is None:
            summary.sale_ids = set()
        summary.sale_ids.add(row["sale_id"])
        summary.sales += 1
        summary.sold_tons += int(row["tons"])
        entry = summary.sold_by.setdefault(
            str(row["commodity"]), {"tons": 0.0, "credits": 0.0, "merits": 0.0, "sales": 0.0}
        )
        entry["tons"] += float(row["tons"] or 0)
        entry["credits"] += float(row["total_sale"] or 0)
        entry["sales"] += 1
        keys = row.keys()
        summary.quay_tons += int(row["quay_tons"] or 0) if "quay_tons" in keys else 0
        summary.backlog_tons += int(row["backlog_tons"] or 0) if "backlog_tons" in keys else 0
        if "from_carrier" in keys and row["from_carrier"]:
            summary.carrier_tons += int(row["tons"] or 0)
        if summary.last_sale_at is None or row["sold_at"] > summary.last_sale_at:
            summary.last_sale_at = row["sold_at"]
        if row["merits"] is None:
            continue
        summary.paired_sales += 1
        summary.merits += int(row["merits"])
        summary.merits_tons += int(row["tons"])
        entry["merits"] += float(row["merits"])
        summary.merit_values.append(int(row["merits"]))
        summary.merit_moments.append(str(row["sold_at"]))
        if "expected_merits" in row.keys() and row["expected_merits"]:
            summary.expected_merits += float(row["expected_merits"])
            summary.expected_paid += int(row["merits"])
        timed = method_history is None or row["sale_id"] in method_history.timed_sale_ids
        if timed and row["loop_s"] is not None and row["loop_s"] >= 60:
            key = f"s{row['session_id']}" if row["session_id"] is not None else f"v{row['visit_id']}-{row['sale_id']}"
            loop = loops.setdefault(key, [0, 0])
            loop[0] = max(loop[0], int(row["loop_s"]))
            loop[1] += int(row["merits"])
        per_ton = row["merits_per_ton"]
        if per_ton is not None and (summary.best_sale is None or per_ton > summary.best_sale["merits_per_ton"]):
            summary.best_sale = {
                "commodity": row["commodity"],
                "station_name": row["station_name"],
                "sold_at": row["sold_at"],
                "merits_per_ton": per_ton,
                "tons": row["tons"],
                "merits": row["merits"],
            }
    for seconds, merits in loops.values():
        summary.loops += 1
        summary.loop_seconds += seconds
        summary.loop_merits += merits
    return summary


def _select(
    conn: sqlite3.Connection,
    table: str,
    address: int | None,
    extra: str,
    order: str,
    limit: int,
    *,
    since: str | None = None,
    filters: dict[str, Any] | None = None,
) -> list:
    """Les lignes d'une table, les plus récentes d'abord. `limit` à 0 : toutes ; `since` : depuis cet horodatage UTC
    (sur la colonne de l'ordre) ; `filters` : colonne → valeur exacte."""
    where = [extra] if extra else []
    params: list[Any] = []
    if address is not None:
        where.append("system_address = ?")
        params.append(address)
    if since is not None:
        where.append(f"{order} >= ?")
        params.append(since)
    for column, value in (filters or {}).items():
        where.append(f"{column} = ?")
        params.append(value)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    params.append(limit if limit > 0 else -1)  # LIMIT -1 : sans limite (SQLite)
    return conn.execute(f"SELECT * FROM {table}{clause} ORDER BY {order} DESC LIMIT ?", params).fetchall()


def list_sessions(
    conn: sqlite3.Connection, address: int | None = None, *, limit: int = 20, since: str | None = None
) -> list[sqlite3.Row]:
    return _select(conn, "mining_sessions", address, "tons > 0", "started_at", limit, since=since)


def list_sales(
    conn: sqlite3.Connection,
    address: int | None = None,
    *,
    limit: int = 20,
    since: str | None = None,
    commodity: str | None = None,
) -> list[sqlite3.Row]:
    filters = {"commodity": commodity} if commodity else None
    return _select(conn, "sales", address, "mined = 1", "sold_at", limit, since=since, filters=filters)


def mined_systems(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """Les systèmes où tu as miné ou vendu du minerai (adresse, nom), par nom : la complétion du filtre « Système » de
    l'onglet Sessions de minage du Bilan."""
    rows = conn.execute(
        "SELECT system_address, MAX(star_system) AS name FROM ("
        " SELECT system_address, star_system FROM mining_sessions WHERE tons > 0"
        " UNION ALL SELECT system_address, star_system FROM sales WHERE mined = 1)"
        " WHERE system_address IS NOT NULL AND star_system IS NOT NULL GROUP BY system_address"
    ).fetchall()
    return sorted(((int(row["system_address"]), str(row["name"])) for row in rows), key=lambda item: item[1].casefold())


def sold_commodities(conn: sqlite3.Connection) -> list[str]:
    """Les marchandises minées que tu as vendues : la liste du filtre « Marchandise » des ventes."""
    rows = conn.execute("SELECT DISTINCT commodity FROM sales WHERE mined = 1 AND commodity IS NOT NULL").fetchall()
    return sorted(str(row["commodity"]) for row in rows)


def list_visits(conn: sqlite3.Connection, address: int | None, *, limit: int = 10) -> list[sqlite3.Row]:
    return _select(conn, "system_visits", address, "", "arrived_at", limit)


def list_donations(conn: sqlite3.Connection, address: int, *, limit: int = 50) -> list[dict[str, Any]]:
    """Tes dons de crédits dans ce système, les plus récents d'abord (montant, mérites appariés, activité)."""
    rows = conn.execute(
        "SELECT completed_at, amount, merits, faction, pp_activity FROM donations WHERE system_address = ?"
        " ORDER BY completed_at DESC LIMIT ?",
        (address, limit),
    ).fetchall()
    return [dict(row) for row in rows]


# --- rendu -----------------------------------------------------------------------------------------


def fmt_stamp(stamp: str | None, *, lang: Lang | None = None) -> str:
    if not stamp:
        return "?"
    try:
        when = parse_timestamp(stamp)
        if lang is not None and len(stamp.strip()) <= 10:
            return lang.day_month(when)
        return lang.date_time(when) if lang is not None else when.strftime("%d/%m %H:%M")
    except (ValueError, OverflowError):
        return "?"


def fmt_duration(seconds: int | None) -> str:
    if seconds is None:
        return "?"
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {(seconds % 3600) // 60:02d}"


def summary_line(data: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Summarize TrialSummary data, optionally using a captured interface language."""
    parts: list[str] = []
    if data.get("sessions"):
        if lang is None:
            text = (
                f"{data['sessions']} session(s) de minage, {data['tons']} t en {fmt_duration(data['mining_seconds'])}"
            )
        else:
            text = lang.ntr(
                "{0} session de minage, {1} t en {2}",
                "{0} sessions de minage, {1} t en {2}",
                data["sessions"],
            ).format(data["sessions"], data["tons"], fmt_duration(data["mining_seconds"]))
        if data.get("tons_per_hour"):
            text += f" ({data['tons_per_hour']:.0f} t/h)"
        parts.append(text)
    if data.get("sales"):
        if lang is None:
            text = f"{data['sales']} vente(s) de minerai, {data['paired_sales']} appariée(s) à des mérites"
        else:
            sold = lang.ntr("{0} vente de minerai", "{0} ventes de minerai", data["sales"]).format(data["sales"])
            paired = lang.ntr(
                "{0} vente appariée à des mérites", "{0} ventes appariées à des mérites", data["paired_sales"]
            ).format(data["paired_sales"])
            text = lang.tr("{0}, {1}").format(sold, paired)
        if data.get("merits_per_ton") is not None:
            if lang is None:
                text += f" : {data['merits_per_ton']:.1f} mérites/t"
            else:
                text += lang.tr(" : {0} mérites/t").format(f"{data['merits_per_ton']:.1f}")
        if data.get("merits_per_hour_mining") is not None:
            if lang is None:
                text += f", {data['merits_per_hour_mining']:.0f} mérites/h au minage"
            else:
                text += lang.tr(", {0} mérites/h au minage").format(f"{data['merits_per_hour_mining']:.0f}")
        if data.get("merits_per_hour") is not None:
            if lang is None:
                text += f", {data['merits_per_hour']:.0f} mérites/h sur {data['loops']} boucle(s) mesurée(s)"
            else:
                text += lang.ntr(
                    ", {0} mérites/h sur {1} boucle mesurée",
                    ", {0} mérites/h sur {1} boucles mesurées",
                    data["loops"],
                ).format(f"{data['merits_per_hour']:.0f}", data["loops"])
        parts.append(text)
    empty = N_("aucun essai")
    return (" ; ".join(parts) or empty) if lang is None else (lang.tr(" ; ").join(parts) or lang.tr(empty))


def render(
    sessions: list[sqlite3.Row],
    sales: list[sqlite3.Row],
    summary: TrialSummary,
    *,
    title: str = "Essais dérivés de tes journaux",
) -> str:
    lines = [title, ""]
    if sessions:
        lines.append("Sessions de minage, les plus récentes d'abord")
        header = (
            f"{'Début (UTC)':<12} {'Système':<22} {'Anneau':<24} {'RES':<8} {'Durée':>7} {'t':>4} {'t/h':>6}"
            f" {'Prosp.':>6} {'Raffiné':<32} {'Fin':<14}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for s in sessions:
            refined = json.loads(s["refined"]) if s["refined"] else {}
            goods = ", ".join(
                f"{terms.term('commodity', k, short=True)} {v}"
                for k, v in sorted(refined.items(), key=lambda kv: -kv[1])
            )
            rate = f"{s['tons_per_hour']:.0f}" if s["tons_per_hour"] else "-"
            lines.append(
                f"{fmt_stamp(s['started_at']):<12} {(s['star_system'] or '?')[:22]:<22}"
                f" {(s['body_name'] or '?')[:24]:<24}"
                f" {terms.term('site', s['res_class'], short=True) if s['res_class'] else '-':<8}"
                f" {fmt_duration(s['duration_s']):>7} {s['tons']:>4} {rate:>6} {s['prospected']:>6}"
                f" {goods[:32]:<32} {s['end_reason']:<14}"
            )
    else:
        lines.append("aucune session de minage dans tes journaux")
    lines.append("")
    if sales:
        lines.append(
            "Ventes de minerai, les plus récentes d'abord (mérites lus dans le PowerplayMerits qui suit la vente)"
        )
        header = (
            f"{'Date (UTC)':<12} {'Système':<22} {'Station':<22} {'Marchandise':<12} {'t':>4} {'cr/t':>7}"
            f" {'Mérites':>7} {'Mér/t':>6} {'Effet':<13} {'Boucle':>7} {'Mér/h':>6}"
        )
        lines.append(header)
        lines.append("-" * len(header))
        for s in sales:
            merits = s["merits"] if s["merits"] is not None else "-"
            per_ton = f"{s['merits_per_ton']:.1f}" if s["merits_per_ton"] is not None else "-"
            per_hour = f"{s['merits_per_hour']:.0f}" if s["merits_per_hour"] is not None else "-"
            lines.append(
                f"{fmt_stamp(s['sold_at']):<12} {(s['star_system'] or '?')[:22]:<22}"
                f" {(s['station_name'] or '?')[:22]:<22}"
                f" {terms.term('commodity', s['commodity'], short=True)[:12]:<12} {s['tons']:>4}"
                f" {s['sell_price'] if s['sell_price'] is not None else '-':>7} {merits:>7} {per_ton:>6}"
                f" {(s['pp_activity'] or '-'):<13} {fmt_duration(s['loop_s']) if s['loop_s'] else '-':>7} {per_hour:>6}"
            )
    else:
        lines.append("aucune vente de minerai dans tes journaux (marchandise minable, prix d'achat moyen nul)")
    lines.append("")
    lines.append(summary_line(summary.as_dict()))
    return "\n".join(lines)


# --- prédictions contre réalité --------------------------------------------------------------------------


def _rate(merits: Any, seconds: Any) -> float | None:
    """Mérites par heure sur `seconds` secondes, None sans durée utilisable."""
    if not merits or not seconds or float(seconds) <= 0:
        return None
    return round(float(merits) / (float(seconds) / 3600.0), 1)


def _share(mining_seconds: Any, loop_seconds: Any) -> float | None:
    """Part de la boucle passée à miner (le reste : trajet, amarrage, vente)."""
    if not mining_seconds or not loop_seconds or float(loop_seconds) <= 0:
        return None
    return round(min(1.0, float(mining_seconds) / float(loop_seconds)), 3)


def best_loops(
    conn: sqlite3.Connection, address: int | None = None, *, limit: int = 5, min_seconds: int = 0
) -> list[dict[str, Any]]:
    """Tes meilleures boucles mesurées, au taux de minage d'abord : ce que le gisement paie par heure minée.

    Une boucle est une session de minage suivie de ses ventes appariées à des mérites. Le taux de minage classe
    les gisements sans les pénaliser du trajet ou d'une prospection difficile ; le taux de boucle, rendu aussi,
    dit ce que l'heure de jeu a vraiment rapporté. `min_seconds` écarte les sessions trop courtes pour extrapoler.
    """
    where = " AND s.system_address = ?" if address is not None else ""
    params: list[Any] = [min_seconds]
    if address is not None:
        params.append(address)
    rows = conn.execute(
        "SELECT s.session_id, s.system_address, s.star_system, s.body_name, s.started_at, s.tons, s.duration_s,"
        " s.tools, MAX(v.loop_s) AS loop_s, SUM(v.merits) AS merits FROM mining_sessions s"
        " JOIN sales v ON v.session_id = s.session_id"
        " WHERE v.merits IS NOT NULL AND v.loop_s >= 60 AND s.duration_s >= ?"
        f"{where} GROUP BY s.session_id",
        params,
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        mining = _rate(row["merits"], row["duration_s"])
        if mining is None:
            continue
        out.append(
            {
                "session_id": row["session_id"],
                "system_address": row["system_address"],
                "star_system": row["star_system"],
                "body_name": row["body_name"],
                "started_at": row["started_at"],
                "tons": row["tons"],
                "duration_s": row["duration_s"],
                "loop_s": row["loop_s"],
                "merits": row["merits"],
                "tools": row["tools"],
                "mining_per_hour": mining,
                "measured_per_hour": _rate(row["merits"], row["loop_s"]),
                "mined_share": _share(row["duration_s"], row["loop_s"]),
            }
        )
    out.sort(key=lambda entry: -float(entry["mining_per_hour"]))
    return out[:limit]


def quay_cargo(conn: sqlite3.Connection) -> dict[str, int]:
    """Tonnes encore en soute sorties de la raffinerie à quai, par marchandise, à la dernière dérivation.

    Le reliquat des bacs pleins, libéré quand une vente fait de la place en soute, ne paie aucun mérite
    (`station_refined_keeps_merits` du fichier de règles, mesuré sur tous tes reliquats) : le guide le dit tant
    qu'il est en soute, pour qu'il parte pour les crédits au lieu d'occuper la place de la cale suivante.
    """
    return _meta_cargo(conn, QUAY_META_KEY)


def backlog_cargo(conn: sqlite3.Connection) -> dict[str, int]:
    """Tonnes encore en soute que la raffinerie a rendues après une place libérée soute pleine (dernière dérivation).

    Traitées pendant que la soute était pleine, elles ne paient pas (`full_hold_refined_keeps_merits`) : le guide
    le dit tant qu'elles sont en soute, et rappelle de faire de la place avant que la soute soit pleine.
    """
    return _meta_cargo(conn, BACKLOG_META_KEY)


def _meta_cargo(conn: sqlite3.Connection, key: str) -> dict[str, int]:
    raw = repo.get_meta(conn, key)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0}


def prediction_ledger(
    conn: sqlite3.Connection,
    address: int | None = None,
    *,
    limit: int = 10,
    since: str | None = None,
    rules: GameRules | None = None,
) -> list[dict[str, Any]]:
    """Measured loops; prediction comparison is unavailable without a trusted publication timeline.

    Preserve observed figures without treating missing attribution as proof that no prior prediction existed.
    ``limit=0`` means all rows; ``since`` bounds the session start timestamp.
    """
    where = " AND s.system_address = ?" if address is not None else ""
    params: list[Any] = [address] if address is not None else []
    if since is not None:
        where += " AND s.started_at >= ?"
        params.append(since)
    params.append(limit if limit > 0 else -1)
    rows = conn.execute(
        "SELECT s.session_id, s.system_address, s.star_system, s.started_at, s.ended_at, s.ship,"
        " s.tools,s.vehicle,s.body_name,s.tons,s.duration_s,"
        " MAX(v.loop_s) AS loop_s, SUM(v.merits) AS merits FROM mining_sessions s"
        " JOIN sales v ON v.session_id = s.session_id"
        f" WHERE v.merits IS NOT NULL AND v.loop_s >= 60{where} GROUP BY s.session_id"
        " ORDER BY s.started_at DESC LIMIT ?",
        params,
    ).fetchall()
    out: list[dict[str, Any]] = []
    owner = outings.owner(conn) if rows and repo.get_meta(conn, outings.PREFIX + "exists") else None

    @cache
    def origins():
        return mining_attribution.single_origin_sales(
            conn, lambda s: s["session_id"], lambda origin: origin is not None
        )

    if owner and rules is None:
        rules = load_rules()
    for row in rows:
        measured = round(float(row["merits"]) / (float(row["loop_s"]) / 3600.0), 1)
        comparison = outings.match(conn, row, owner, origins, rules) if owner else {}
        if comparison.get("prediction_status") == "tracked_outing" and comparison["predicted_per_hour"] > 0:
            comparison["ratio"] = measured / comparison["predicted_per_hour"]
        out.append(
            {
                "session_id": row["session_id"],
                "system_address": row["system_address"],
                "star_system": row["star_system"],
                "started_at": row["started_at"],
                "body_name": row["body_name"],
                "tons": row["tons"],
                "loop_s": row["loop_s"],
                "merits": row["merits"],
                "duration_s": row["duration_s"],
                "measured_per_hour": measured,
                "mining_per_hour": _rate(row["merits"], row["duration_s"]),
                "mined_share": _share(row["duration_s"], row["loop_s"]),
                "predicted_per_hour": None,
                "predicted_confidence": None,
                "predicted_at": None,
                "ratio": None,
                "prediction_status": "timeline_unconfirmed",
                **comparison,
            }
        )
    return out


def tracked_prediction(row: Mapping[str, Any], lang: Lang) -> tuple[str, str] | None:
    if row.get("prediction_status") not in {"tracked_outing", "changed_outing"}:
        return None
    predicted = lang.tr(N_("{0}/h prévus le {1}")).format(
        lang.num(row["predicted_per_hour"]),
        lang.date_time(parse_timestamp(row["predicted_at"]).astimezone(), year=True),
    )
    if row["prediction_status"] == "changed_outing":

        def fact(prefix: str) -> str:
            return " · ".join(
                (
                    ship_name(row[f"{prefix}_ship"]) or "?",
                    row[f"{prefix}_site"],
                    lang.tr(METHOD_LABELS.get(row[f"{prefix}_method"], "?")),
                    row.get(f"{prefix}_station") or "?",
                )
            )

        changes = lang.tr(N_("Prévu · {0}. Observé · {1}.")).format(fact("planned"), fact("actual"))
        if row.get("different_hull"):
            changes += " " + lang.tr(N_("Autre exemplaire du vaisseau."))
        return predicted, changes
    return predicted, lang.pct(row.get("ratio"), digits=0) if row.get("ratio") is not None else "-"


def render_ledger(rows: list[dict[str, Any]]) -> list[str]:
    """One line per observed loop; the unavailable prediction is not an absence claim."""
    lines: list[str] = []
    for row in rows:
        where = row.get("body_name") or row.get("star_system") or "?"
        comparison = tracked_prediction(row, i18n.interface())
        if comparison:
            lines.append(
                f"{fmt_stamp(row['started_at'])} {where} · {comparison[0]} · "
                f"{row['measured_per_hour']}/h · {comparison[1]}"
            )
            continue
        lines.append(
            N_("{0} {1} : prédiction indisponible, mesuré {2}/h ({3} mérites en {4})")
            .format(
                fmt_stamp(row["started_at"]),
                where,
                f"{row['measured_per_hour']:,.0f}",
                row["merits"],
                fmt_duration(row["loop_s"]),
            )
            .replace(",", "\u202f")
        )
    return lines
