# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Estimate merit rates from measured throughput, sale value and Powerplay modifiers.

Confidence A requires local throughput and yield at the selected price. B uses measured factors from local or
other sites. C includes a rules-based factor or an uncertain assumption. Missing indispensable inputs leave the
rate unavailable. Historical loop payments retain their original price, cargo mix and losses.

Calibrate the sale law against the standard, non-vulnerable baseline after removing activity and squadron
bonuses. In the absence of enough baseline sales, retain the configured coefficient and estimate relative system
and penalty factors separately. Historical sales use the same law at the time of sale.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import chain
from statistics import median
from typing import Any

from emerit import mining_attribution, pledge, ship_roles, terms
from emerit import rank_prose as prose
from emerit.i18n import N_, Lang, Nn_
from emerit.journal.market_snapshot import rarity_items
from emerit.loops import DELIVERY_KIND, LevelOf, LoopMeasures, SystemLevel
from emerit.loops import measure as measure_loops
from emerit.market_facts import MarketRarityReader, MarketSaleFact
from emerit.mining_loops import MiningLoopMeasures
from emerit.msg import Ctx, Date
from emerit.powerplay import activity_for, parse_timestamp
from emerit.rules import (
    METHOD_LABELS,
    PENALTY_LEVELS,
    GameRules,
    ScoreRules,
    merits_before_advantage,
    normalize_ring_class,
)
from emerit.storage import repo
from emerit.trials import (
    RhinoWork,
    TrialSummary,
    rhino_work,
    rounded_rig_rate,
    whole_sortie_measured,
    whole_sortie_rate_per_rig,
)

# Le minage au cœur a sa famille (D200, 5 octobre 2026) : son débit tient au nombre de cœurs trouvés et ouverts, pas
# à la présence d'une marchandise dans les astéroïdes ni au débit de tes sessions au laser. Ramené à la présence en
# surface (D195), il tombait à 0 à 1 t/h en hotspot (la monazite, la sérendibite ou la rhodplumsite ne se lisent jamais
# en surface : 0 sur 897 astéroïdes d'anneaux à hotspot de monazite), dans 308 Destinations quand le cœur était coché.
# Seules tes sessions qui ouvrent un cœur (`AsteroidCracked`) le mesurent ; sans elles, pas de débit, pas de score.
FAMILY_OF_METHOD = {
    "laser": "asteroid",
    "abrasion": "abrasion",
    "subsurface": "subsurface",
    "core": "core",
    "planetary": "planetary",
}
SEPARATE_ASTEROID_METHODS = frozenset({"core", "abrasion", "subsurface"})
FAMILY_LABELS = {
    "asteroid": N_("au laser"),
    "core": N_("au cœur"),
    "planetary": N_("planétaire"),
    "abrasion": METHOD_LABELS["abrasion"],
    "subsurface": METHOD_LABELS["subsurface"],
}
# les familles dont les astéroïdes rendent des fragments : l'avantage d'escadron sur les fragments y vaut
FRAGMENT_FAMILIES = frozenset({"asteroid", *SEPARATE_ASTEROID_METHODS})
# « loi » : une loi mesurée livrée dans le fichier de règles (l'acquisition, `[score.acquisition]`, 2 octobre 2026) :
# elle ne fait pas tomber la confiance à C comme une valeur communautaire
SOURCE_LABELS = {
    "site": N_("mesuré ici"),
    # en acquisition, le minerai s'extrait dans un appui : ses sessions y sont mesurées, pas ici (2 octobre 2026)
    "appui": N_("mesuré à l'appui"),
    "toi": N_("tes mesures"),
    "loi": N_("loi mesurée (fichier de règles)"),
    "règles": N_("fichier de règles"),
}
CONFIDENCE_HELP = {
    "A": N_("A : débit et rendement du système mesurés ici (tes sessions, tes ventes), au prix retenu"),
    "B": N_("B : débit, mérites par tonne et pénalités issus de tes mesures, ici ou ailleurs"),
    "C": N_(
        "C : au moins un facteur vient des règles, une donnée manque ou une hypothèse incertaine est utilisée"
        " (composition, cadence exacte de minage de cette configuration ou trajet non mesurés)"
    ),
}
CONFIDENCE_C_UI = N_(
    "C : au moins un facteur vient des règles, une donnée manque ou une hypothèse incertaine est utilisée"
    " (composition, cadence exacte de minage de cette configuration ou trajet non mesurés)"
)
STANDARD_KEY = "standard:standard"


def effect_word(effect: str | None, lang: str | None = None) -> str:
    """Un effet Powerplay dans le détail d'un score (« déstabilisation », « Undermining ») : un terme du jeu, ceux du
    classement quand il se calcule ; « ? » sans effet."""
    return prose.term("effect", effect, lang) if effect else "?"


# début du détail d'un facteur de pénalités quand ni la SSP ni la BFP ne sont connues : le score le redit en note
UNREAD_PENALTIES = N_("pénalités non relevées (SSP, BFP)")


@dataclass(frozen=True)
class Factor:
    value: float | None
    source: str | None = None
    detail: str = ""
    # ce que la fiche doit en dire en note, quand le facteur n'est pas mesuré pour ce qu'il chiffre (hors `as_dict`)
    note: str = ""
    # débit hors hotspot ramené à la présence de la marchandise visée : la part gardée du débit de référence, sous 1
    # (`_plain_presence`) ; None quand rien n'a été ramené (hors `as_dict`)
    scale: float | None = None
    # Missing observations are a property of the factor, independent of its display text.
    unread_penalties: bool = False
    old_quote: bool = field(default=False, kw_only=True)
    # Unrounded travel and sale time for the admitted acquisition route, excluding mining.
    trip_seconds: float | None = field(default=None, kw_only=True)

    def as_dict(self) -> dict[str, Any]:
        return {"value": self.value, "source": self.source, "detail": self.detail}


@dataclass(frozen=True)
class Context:
    """Ce que le système ajoute au calcul : activité Powerplay, bonus de ta puissance, pénalités affichées."""

    activity: str | None = None
    bonus: float = 0.0
    ssp: str | None = None
    bfp: str | None = None
    # au moins une des deux pénalités est déduite de tes relevés, pas lue dans le panneau du jeu
    estimated: bool = False
    readings: int = 0
    # rendement mesuré de ce système (mérites reçus / mérites de la formule) et nombre de ventes
    system_ratio: float | None = None
    system_samples: int = 0
    # ventes appariées de ce système faites dans un état Powerplay qu'il a quitté : hors du rendement, et dites
    system_stale: int = 0
    # vulnérabilité de la puissance visée à la vente de minerai (Zemina Torval : ×1,5 en Undermining), 1.0 sinon
    vulnerability: float = 1.0
    target_power: str | None = None
    # éthos de ta puissance pour la vente de minerai dans cet effet (Zemina Torval en renforcement : ×1,5) : un
    # facteur à part de la vulnérabilité, qui ne vaut que contre la puissance visée
    ethos: float = 1.0
    # avantage d'escadron sur les mérites (+10 % Powerplay) : il multiplie ce que paie une vente, gardé à part de
    # la vulnérabilité pour que le détail dise laquelle des deux vaut quoi
    merit_bonus: float = 0.0
    merit_bonus_label: str = ""
    # taux de ce système sondé par tes dons de crédits : rendement annoncé (même échelle que `system_ratio`),
    # nombre de dons payés, mérites par million donné (bonus retiré)
    donation_ratio: float | None = None
    donation_samples: int = 0
    donation_rate: float | None = None

    @property
    def penalty_key(self) -> str | None:
        return f"{self.ssp}:{self.bfp}" if self.ssp and self.bfp else None


@dataclass(frozen=True)
class Calibration:
    """Ce que tes journaux permettent de mesurer en dehors d'un site donné."""

    tons_per_hour: dict[str, float] = field(default_factory=dict)
    session_samples: dict[str, int] = field(default_factory=dict)
    merits_coefficient: float | None = None
    merits_samples: int = 0
    coefficient_note: str = ""
    lot_tons: float | None = None
    lot_samples: int = 0
    ship: str | None = None  # vaisseau dont les sessions ont fixé le débit, si assez nombreuses
    # outillage de coupe courant (dernier Loadout) : les débits ne se comparent qu'à outillage égal, la
    # salve du Type-11 arrachant bien plus de fragments par astéroïde qu'un laser
    tools: str | None = None
    tools_samples: int = 0
    # part du temps de boucle passée à miner (médiane de tes boucles mesurées : session puis ventes appariées)
    loop_share: float | None = None
    loop_samples: int = 0
    # tes sorties mesurées du Rhino, partout, en trois temps (`trials.RhinoWork`, D217) : le débit au travail d'une
    # boucle au sol quand le site n'en a pas
    rhino: RhinoWork | None = None
    # effet des hotspots appris sur tes prospections : marchandise -> taux de présence mesuré / a priori de la table
    hotspot_gain: dict[str, float] = field(default_factory=dict)
    hotspot_samples: dict[str, int] = field(default_factory=dict)
    # débit selon le contexte du site : sessions dans un hotspot de la marchandise principale raffinée, ou non
    # (médianes ; vaisseau courant dès qu'il a assez de sessions dans ce contexte, sinon tous vaisseaux)
    hotspot_rate: float | None = None
    hotspot_rate_samples: int = 0
    hotspot_rate_ship: str | None = None
    plain_rate: float | None = None
    plain_rate_samples: int = 0
    plain_rate_ship: str | None = None
    # tes sessions en hotspot une à une : (t/h, marchandise principale raffinée, classe de l'anneau, à ton outillage
    # du moment) ; le débit d'un hotspot se lit sur celles de sa marchandise, sinon se ramène à sa présence (D195)
    hotspot_sessions: tuple[tuple[float, str, str | None, bool], ...] = ()
    # tes sessions hors hotspot, de même : (t/h, marchandise principale raffinée, classe de l'anneau, à ton outillage)
    plain_sessions: tuple[tuple[float, str, str | None, bool], ...] = ()
    # part du débit hors hotspot sur le débit en hotspot, mesurée sur un même vaisseau (médiane par vaisseau
    # ayant assez de sessions dans les deux contextes), et nombre de ces vaisseaux
    plain_share: float | None = None
    plain_share_ships: int = 0
    # la présence qui fonde le débit hors hotspot de référence (D195) : médiane, sur les sessions qui le fixent, de la
    # part des astéroïdes hors hotspot qui portent ce que tu y minais (`GameRules.frequency_of`) ; tes sessions hors
    # hotspot quand elles le mesurent, sinon tes sessions en hotspot (la part `plain_rate_share` des règles décrit leur
    # marchandise hors de son hotspot). None sans assez de sessions de marchandise et de classe d'anneau connues
    plain_presence: float | None = None
    plain_presence_samples: int = 0
    # primes : crédits de prime par mérite, mesurés sur tes kills payés. Par système (le taux d'un système
    # porte tout ce que le jeu y applique) et par type de cible (le repli quand le système est inconnu de toi).
    # (système, effet) -> crédits par mérite avant l'avantage d'escadron, et primes ; par effet ensuite
    bounty_rates: dict[tuple[int, str], float] = field(default_factory=dict)
    bounty_samples: dict[tuple[int, str], int] = field(default_factory=dict)
    bounty_rate_by_target: dict[str, float] = field(default_factory=dict)
    bounty_target_samples: dict[str, int] = field(default_factory=dict)
    # ton débit de chasse : crédits de prime par heure, médiane de tes sessions de chasse, et leur nombre
    bounty_credits_per_hour: float | None = None
    bounty_hour_samples: int = 0
    # débit par terrain (res_hazardous, res_high, res, res_low, nav_beacon) : mesuré le 22/09/2026, un
    # RES Danger vaut près de quatre fois un RES Pauvre, et la médiane globale ne dit ni l'un ni l'autre
    bounty_speed_by_site: dict[str, float] = field(default_factory=dict)
    bounty_site_samples: dict[str, int] = field(default_factory=dict)
    # remises (cartographie, exobiologie, sauvetage) : crédits de données par mérite, par genre puis par
    # système de remise. Elles ne paient que dans un système de ta puissance (mesuré : 1,6 milliard de
    # crédits rendus ailleurs, zéro mérite), et d'un système à l'autre le taux va du simple au triple.
    handin_rates: dict[str, dict[int, float]] = field(default_factory=dict)
    handin_samples: dict[str, dict[int, int]] = field(default_factory=dict)
    handin_rate_by_kind: dict[str, float] = field(default_factory=dict)
    handin_kind_samples: dict[str, int] = field(default_factory=dict)
    # ce que paie un objet rendu, par type (boîte noire, débris d'épave, nacelle) : pour le sauvetage, les
    # crédits ne disent rien — c'est l'objet qui compte. Genre -> type d'objet -> (mérites par objet, objets)
    handin_per_item: dict[str, dict[str, tuple[float, int]]] = field(default_factory=dict)
    # ce que rapporte une action tentée (scans surtout), par genre et par type de cible :
    # (mérites par action, actions tentées, actions payées). Un scan muet compte dans la moyenne.
    action_yield: dict[tuple[str, str], tuple[float, int, int]] = field(default_factory=dict)
    # dons de crédits des missions, par type de cible : (mérites par million, nombre de dons payés)
    donation_yield: dict[str, tuple[float, int]] = field(default_factory=dict)
    # les observations une à une, quand elles sont trop rares pour une moyenne : (genre, cible) ->
    # [(système, unités, mérites, date)]. Une prime d'assignation tombée au même instant se verrait ici.
    action_samples: dict[tuple[str, str], list[tuple[str, int, int, str]]] = field(default_factory=dict)
    # reventes de marchandises achetées : (jour, marchandise, système, cible, tonnes, vente, marge, mérites, mérites
    # attendus d'une revente au marché inondé ou None, D239)
    market_sales: list[tuple[str, str, str, str, int, int, float, int, float | None]] = field(default_factory=list)
    # kills de vaisseaux de puissance : cible -> (mérites médians par kill, nombre de kills)
    power_kill_merits: dict[str, tuple[float, int]] = field(default_factory=dict)
    # unité des agents de puissance, mérites ÷ (poids du rang + part du crime) : par cible, puis par système,
    # (unité médiane, kills au rang connu). C'est elle qui passe d'un rang à l'autre, et elle change par système
    power_kill_units: dict[str, tuple[float, int]] = field(default_factory=dict)
    power_kill_units_by_system: dict[tuple[int, str], tuple[float, int]] = field(default_factory=dict)
    # poids moyen du rang de tes victimes payées, et nombre de kills au rang connu : ce que tu abats d'habitude
    power_kill_weight: tuple[float, int] | None = None
    # ta cadence par genre d'action : (actions par heure de session, nombre de sessions mesurées)
    action_speed: dict[str, tuple[float, int]] = field(default_factory=dict)
    # ce que paie une action LÀ, dans cet effet : (genre, système, effet) -> (mérites par action, actions, payées)
    action_yield_by_system: dict[tuple[str, int, str], tuple[float, int, int]] = field(default_factory=dict)
    # dates des dernières mesures ; les avantages d'escadron sont retirés des mesures là et quand ils valaient (celui
    # des fragments de chaque session, celui des mérites de chaque vente et de chaque don), puis rendus à part
    last_session_at: str | None = None
    last_sale_at: str | None = None
    # sessions dont le débit portait l'avantage d'escadron sur les fragments, retiré au calibrage (2 octobre 2026)
    fragments_sessions: int = 0
    # panier réel : mérites par tonne de tout ce que tu as vendu d'un site, rapportés à ceux de sa meilleure
    # marchandise (médiane par site vendu, au moins deux marchandises)
    basket_ratio: float | None = None
    basket_samples: int = 0
    # pénalités apprises : "ssp:bfp" -> multiplicateur médian observé, et nombre de ventes
    penalties: dict[str, float] = field(default_factory=dict)
    penalty_samples: dict[str, int] = field(default_factory=dict)
    # rendement mesuré d'un système : médiane du rapport entre mérites reçus et mérites de la formule,
    # sur tes ventes appariées de ce système faites dans son état Powerplay d'aujourd'hui, et nombre de ces ventes.
    # Il passe devant les multiplicateurs indicatifs : il porte tout ce que le jeu applique là-bas, pénalités
    # comprises et inconnues aussi. Rapporté à la loi utilisée par le score (`coefficient_base` dit son niveau) :
    # la tienne dès `min_samples` ventes en Standard/Standard, celle du fichier de règles sinon.
    system_ratios: dict[int, float] = field(default_factory=dict)
    system_samples: dict[int, int] = field(default_factory=dict)
    # ventes appariées d'un système faites dans un autre état Powerplay que celui d'aujourd'hui : elles ne disent
    # plus son rendement (la SSP suit l'état), et la fiche peut le dire
    stale_samples: dict[int, int] = field(default_factory=dict)
    # dons de crédits : taux par système (mérites par million donné, bonus retiré) et dons payés ; rendement
    # qu'ils annoncent une fois l'échelle calée sur les systèmes à la fois minés et sondés (médiane des rapports
    # rendement mesuré / taux des dons), et nombre de ces systèmes
    donation_rates: dict[int, float] = field(default_factory=dict)
    donation_samples: dict[int, int] = field(default_factory=dict)
    donation_ratios: dict[int, float] = field(default_factory=dict)
    donation_scale: float | None = None
    donation_scale_samples: int = 0
    # boucles de puissance (`loops.measure`) : tes boucles départ ⇄ cible, tes collectes et ton rang, tes livraisons et
    # tes reventes à bas prix ; la valeur d'une unité livrée par effet passe aussi dans `action_yield`, celle d'un
    # système reste dans `loops.deliveries`, effet par effet
    loops: LoopMeasures = field(default_factory=LoopMeasures)
    comparison_fingerprint: str | None = field(default=None, kw_only=True)
    mining_history: tuple[MiningSample, ...] = field(default=(), repr=False, compare=False, kw_only=True)
    mining_rate_basis: str | None = field(default=None, kw_only=True)
    mining_rate_models: tuple[str, ...] = field(default=(), kw_only=True)
    local_trip_history: tuple[LocalTripSample, ...] = field(default=(), repr=False, compare=False, kw_only=True)
    local_trip: LocalTrip | None = field(default=None, kw_only=True)
    rhino_sortie_per_rig: float | None = field(default=None, kw_only=True)
    laser_basket: tuple[float | None, int] | None = field(default=None, kw_only=True)
    laser_loop: tuple[float | None, int] | None = field(default=None, kw_only=True)
    # Preserve the final positional constructor field and native observation
    # order. Fleet projections above are keyword-only.
    modern_kill_rewards: frozenset[str] | None = field(default=None, kw_only=True)
    modern_kill_units: frozenset[tuple[int | None, str]] | None = field(default=None, kw_only=True)
    market_sale_facts: tuple[MarketSaleFact, ...] = ()

    def basket_reference(self, method: str | None) -> tuple[float | None, int]:
        if method == "laser" and self.laser_basket is not None:
            return self.laser_basket
        return self.basket_ratio, self.basket_samples

    def loop_reference(self, method: str | None) -> tuple[float | None, int]:
        if method == "laser" and self.laser_loop is not None:
            return self.laser_loop
        return self.loop_share, self.loop_samples

    def as_dict(self) -> dict[str, Any]:
        return {
            "tons_per_hour": dict(self.tons_per_hour),
            "session_samples": dict(self.session_samples),
            "merits_coefficient": self.merits_coefficient,
            "merits_samples": self.merits_samples,
            "coefficient_note": self.coefficient_note,
            "lot_tons": self.lot_tons,
            "lot_samples": self.lot_samples,
            "penalties": dict(self.penalties),
            "penalty_samples": dict(self.penalty_samples),
            "system_ratios": dict(self.system_ratios),
            "system_samples": dict(self.system_samples),
            "tools": self.tools,
            "tools_samples": self.tools_samples,
            "hotspot_rate": self.hotspot_rate,
            "hotspot_rate_samples": self.hotspot_rate_samples,
            "plain_rate": self.plain_rate,
            "plain_rate_samples": self.plain_rate_samples,
            "basket_ratio": self.basket_ratio,
            "basket_samples": self.basket_samples,
            "donation_rates": dict(self.donation_rates),
            "donation_samples": dict(self.donation_samples),
            "donation_ratios": dict(self.donation_ratios),
            "donation_scale": self.donation_scale,
            "donation_scale_samples": self.donation_scale_samples,
        }


SystemNow = dict[int, tuple[str | None, str | None]]


def _system_now(conn: sqlite3.Connection, cache: SystemNow, address: int) -> tuple[str | None, str | None]:
    """État Powerplay et faction qui contrôle un système, tels que la base les connaît aujourd'hui (lus une fois)."""
    if address not in cache:
        row = conn.execute(
            "SELECT powerplay_state, controlling_faction FROM systems WHERE system_address = ?", (address,)
        ).fetchone()
        cache[address] = (row[0], row[1]) if row is not None else (None, None)
    return cache[address]


def _same_state(then: Any, now: str | None) -> bool:
    """Une vente ou un don faits dans l'état `then` disent-ils encore ce que paie le système, dans l'état `now` ? Oui
    à état égal, et faute de savoir l'un des deux."""
    return not then or not now or str(then) == str(now)


def _reading_label(readings: Any, state: Any, moment: str) -> str | None:
    """« ssp:bfp » du relevé de pénalités qui vaut pour une vente ou un don faits à cet instant dans cet état
    Powerplay : un relevé complet fait dans le même état (la SSP suit l'état), le plus proche dans le temps ; None
    sinon. Un relevé dont l'état n'est pas connu vaut pour tous."""
    usable = [
        reading
        for reading in readings or ()
        if reading["ssp"] and reading["bfp"] and _same_state(state, reading["powerplay_state"])
    ]
    if not usable:
        return None

    def gap(reading: Mapping[str, Any]) -> float:
        try:
            return abs((parse_timestamp(str(reading["observed_at"])) - parse_timestamp(moment)).total_seconds())
        except ValueError:
            return math.inf

    chosen = min(usable, key=gap)
    return f"{chosen['ssp']}:{chosen['bfp']}"


def donation_rates(
    conn: sqlite3.Connection,
    rules: GameRules,
    power: str | None,
    focus: Mapping[tuple[int, str], tuple[bool, str | None] | bool] | None = None,
    *,
    squadron: Mapping[str, str] | None = None,
    systems: SystemNow | None = None,
) -> dict[int, dict[str, Any]]:
    """Estimate merit rates per million credits by system in its current Powerplay state. Reverse the squadron
    bonus before forming each donation's rounding interval. Use the midpoint of the common interval, or the
    median of individual midpoints when there is no overlap.
    """
    focus_seen = focus if focus is not None else repo.focus_decisions(conn, rules.focus)
    state = squadron if squadron is not None else repo.squadron_state(conn)
    cache: SystemNow = systems if systems is not None else {}
    grouped: dict[int, list[tuple[float, float, float, str, str | None]]] = {}
    for row in repo.paid_donations(conn, None):
        earned_power = pledge.payment_power(conn, row, power)
        activity = row["pp_activity"]
        if row["reward_id"] is not None:
            if not earned_power:
                continue
            activity = activity_for(
                row["controlling_power"], row["powerplay_state"], earned_power, rules.hostile_states
            )
        if activity != "undermining":
            continue
        address = int(row["system_address"])
        state_now, faction = _system_now(conn, cache, address)
        if not _same_state(row["powerplay_state"], state_now):
            continue
        bonus = rules.bonus(earned_power, "undermining") if earned_power else 0.0
        # un don fait un jour où tu as relevé le système ciblé : le bonus ciblé retiré aussi
        if bonus and repo.focus_for_power(
            focus_seen.get((address, rules.focus.day(str(row["completed_at"])))), earned_power
        ):
            bonus += rules.bonus(earned_power, "focused_undermining")
        scale = 1e6 / float(row["amount"]) / (1.0 + bonus)
        advantage = rules.merit_advantage(state, str(row["completed_at"]), system_faction=faction)
        merits = float(merits_before_advantage(int(row["merits"]), advantage))
        bounds = (merits * scale, (merits + 1.0) * scale, (merits + 0.5) * scale)
        grouped.setdefault(address, []).append((*bounds, str(row["completed_at"]), row["star_system"]))
    out: dict[int, dict[str, Any]] = {}
    for address, bounds in grouped.items():
        low, high = max(b[0] for b in bounds), min(b[1] for b in bounds)
        if low < high:
            rate = (low + high) / 2.0
        else:
            middles = sorted(b[2] for b in bounds)
            rate, low, high = median(middles), middles[0], middles[-1]
        out[address] = {
            "rate": round(rate, 3),
            "low": round(low, 3),
            "high": round(high, 3),
            "donations": len(bounds),
            "last_at": max(b[3] for b in bounds),
            "name": bounds[-1][4],
        }
    return out


def _beacon_hunts(conn: sqlite3.Connection, amounts: dict[int, int]) -> Iterator[tuple[datetime, datetime, int, str]]:
    """Time the whole visit from drop to departure, even if it yielded only one reward.

    The derived bounty supplies the site identity. Do not mix separate drops, use
    reconnections as a departure time or extrapolate from an unfinished visit.
    """
    if not amounts:
        return
    events = []
    for row in repo.beacon_hunt_events(conn):
        try:
            events.append((parse_timestamp(row["timestamp"]), row))
        except ValueError:
            continue
    # Match derivation order, with file and line order breaking UTC ties.
    events.sort(key=lambda item: item[0])
    start = file_id = None
    total = 0
    for moment, row in events:
        event = row["event"]
        if row["file_id"] != file_id:
            start, file_id, total = None, row["file_id"], 0
        if event == "Bounty":
            total += amounts.get(row["event_id"], 0)
            continue
        if (
            start is not None
            and total
            and moment > start
            and event in ("SupercruiseEntry", "SupercruiseDestinationDrop", "Docked", "FSDJump", "CarrierJump")
        ):
            yield start, moment, total, "compromised_nav_beacon"
        start = moment if event == "SupercruiseDestinationDrop" else None
        total = 0


def _bounty_rates(
    conn: sqlite3.Connection, rules: GameRules
) -> tuple[
    dict[tuple[int, str], float],
    dict[tuple[int, str], int],
    dict[str, float],
    dict[str, int],
    float | None,
    int,
    dict[str, float],
    dict[str, int],
]:
    """Measure bounty credits per merit by system and effect, excluding power kills. Reverse the squadron bonus for
    each award before pooling. Use an effect-level fallback for unvisited hunting sites. Time compromised beacons
    by complete visits and other hunting sessions by the configured idle interval.
    """
    by_system: dict[tuple[int, str], list[float]] = {}
    by_target: dict[str, list[float]] = {}
    powers = set(rules.headquarters)
    squadron = repo.squadron_state(conn)
    cache: SystemNow = {}
    for row in repo.paid_bounties(conn):
        merits = int(row["merits"] or 0)
        amount = int(row["amount"] or 0)
        if merits <= 0 or amount <= 0:
            continue
        if str(row["victim_faction"] or "") in powers:
            continue  # un vaisseau de puissance suit sa propre loi : 400 cr de prime pour 207 mérites
        address = int(row["system_address"])
        _state, faction = _system_now(conn, cache, address)
        advantage = rules.merit_advantage(squadron, str(row["killed_at"]), system_faction=faction)
        rate = amount / max(1, int(merits_before_advantage(merits, advantage)))
        target = str(row["pp_activity"] or "")
        by_system.setdefault((address, target), []).append(rate)
        if target:
            by_target.setdefault(target, []).append(rate)
    rates = {address: round(median(values), 1) for address, values in by_system.items()}
    samples = {address: len(values) for address, values in by_system.items()}
    target_rates = {key: round(median(values), 1) for key, values in by_target.items()}
    target_samples = {key: len(values) for key, values in by_target.items()}

    idle = timedelta(minutes=rules.verification.bounty_idle_minutes)
    # une session de chasse : des kills rapprochés sur le MÊME terrain (changer de terrain la coupe)
    sessions: list[list[Any]] = []  # [début, fin, crédits, terrain]
    beacon_amounts = {}
    previous = None
    for row in repo.bounty_kills(conn):
        moment = parse_timestamp(row["killed_at"])
        amount = int(row["amount"] or 0)
        site = str(row["site"] or "")
        if moment is None or amount <= 0:
            continue
        if site == "compromised_nav_beacon":
            beacon_amounts[row["event_id"]] = amount
            previous = None
        elif previous and site == previous[3] and moment - previous[1] <= idle:
            previous[1], previous[2] = moment, previous[2] + amount
        else:
            previous = [moment, moment, amount, site]
            sessions.append(previous)
    speeds: list[float] = []
    by_site: dict[str, list[float]] = {}
    for start, end, total, site in chain(sessions, _beacon_hunts(conn, beacon_amounts)):
        if (end - start).total_seconds() < rules.verification.bounty_min_session_seconds:
            continue
        speed = total / ((end - start).total_seconds() / 3600.0)
        speeds.append(speed)
        if site:
            by_site.setdefault(site, []).append(speed)
    per_hour = round(median(speeds)) if speeds else None
    site_speeds = {site: round(median(values)) for site, values in by_site.items()}
    site_samples = {site: len(values) for site, values in by_site.items()}
    return rates, samples, target_rates, target_samples, per_hour, len(speeds), site_speeds, site_samples


def _handin_rates(
    conn: sqlite3.Connection,
    rules: GameRules,
) -> tuple[
    dict[str, dict[int, float]],
    dict[str, dict[int, int]],
    dict[str, float],
    dict[str, int],
    dict[str, dict[str, tuple[float, int]]],
    dict[tuple[str, str], tuple[float, int, int]],
]:
    """Ce que paient tes remises : crédits de données par mérite, par genre et par système.

    La médiane, comme ailleurs : une rafale de mérites mal rattachée ne doit pas déplacer le taux."""
    by_system: dict[str, dict[int, list[float]]] = {}
    by_kind: dict[str, list[float]] = {}
    for row in repo.paid_handins(conn):
        merits = int(row["merits"] or 0)
        credits = int(row["credits"] or 0)
        kind = str(row["kind"] or "")
        if merits <= 0 or credits <= 0 or not kind:
            continue
        rate = credits / merits
        by_system.setdefault(kind, {}).setdefault(int(row["system_address"]), []).append(rate)
        by_kind.setdefault(kind, []).append(rate)
    rates = {
        kind: {address: round(median(values)) for address, values in systems.items()}
        for kind, systems in by_system.items()
    }
    samples = {
        kind: {address: len(values) for address, values in systems.items()} for kind, systems in by_system.items()
    }
    kind_rates = {kind: round(median(values)) for kind, values in by_kind.items()}
    kind_samples = {kind: len(values) for kind, values in by_kind.items()}
    # ce que rapporte un objet rendu, par type : le total des mérites sur le total des objets du même nom
    per_item: dict[str, dict[str, list[tuple[int, int]]]] = {}
    for row in repo.paid_handins(conn):
        items = int(row["items"] or 0)
        merits = int(row["merits"] or 0)
        label = str(row["detail"] or "")
        # seul le sauvetage se compte à l'objet : une donnée vendue se compte à sa valeur, pas au système
        if str(row["kind"]) != "salvage" or items <= 0 or merits <= 0 or not label:
            continue
        per_item.setdefault(str(row["kind"]), {}).setdefault(label, []).append((items, merits))
    # médiane des remises, pas somme sur somme : le jeu écrit parfois la prime d'une assignation dans la même
    # seconde qu'une remise (2 800 mérites collés à une boîte noire), et une somme s'en trouverait triplée
    by_item = {
        kind: {label: (median(m / i for i, m in pairs), sum(i for i, _m in pairs)) for label, pairs in labels.items()}
        for kind, labels in per_item.items()
    }
    # le dénominateur est l'UNITÉ : un scan en vaut une, une livraison en vaut autant que d'unités livrées
    groups: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for row in repo.handin_units(conn):
        groups.setdefault((str(row["kind"]), str(row["pp_activity"] or "")), []).append(
            (int(row["items"] or 1), int(row["merits"] or 0))
        )
    yields = {key: found for key, entries in groups.items() if (found := action_yield(entries, rules)) is not None}
    return rates, samples, kind_rates, kind_samples, by_item, yields


def action_yield(entries: Sequence[tuple[int, int]], rules: GameRules) -> tuple[float, int, int] | None:
    """Estimate merits per unit across hand-ins, including unpaid units. When an isolated payout dominates total
    merits, multiply the median paid rate by the share of paid units. Return no estimate when no award has been
    observed.
    """
    units = sum(count for count, _merits in entries)
    merits = sum(gain for _count, gain in entries)
    paid = [(count, gain) for count, gain in entries if gain > 0]
    if units <= 0 or merits <= 0 or not paid:
        return None
    if max(gain for _count, gain in paid) > rules.verification.isolated_gain_share * merits:
        share = sum(count for count, _gain in paid) / units
        return float(median(gain / max(1, count) for count, gain in paid)) * share, units, len(paid)
    return merits / units, units, len(paid)


def _action_yield_by_system(
    conn: sqlite3.Connection, rules: GameRules
) -> dict[tuple[str, int, str], tuple[float, int, int]]:
    """Measure action payouts by action kind, system and Powerplay effect. Local evidence takes precedence and
    remains specific to the effect in which it was collected.
    """
    groups: dict[tuple[str, int, str], list[tuple[int, int]]] = {}
    for row in repo.handin_units(conn):
        if row["system_address"] is None:
            continue
        key = (str(row["kind"]), int(row["system_address"]), str(row["pp_activity"] or ""))
        groups.setdefault(key, []).append((1, int(row["merits"] or 0)))
    out: dict[tuple[str, int, str], tuple[float, int, int]] = {}
    for key, entries in groups.items():
        found = action_yield(entries, rules)
        if found is not None:
            out[key] = (round(found[0], 2), found[1], found[2])
    return out


def _eligible_power_victim(row: sqlite3.Row, rules: GameRules) -> bool:
    victim, controller = row["victim_power"], row["controlling_power"]
    if victim not in rules.headquarters:
        return False
    if rules.power_kills.legacy_reward(row["killed_at"], row["game_version"]):
        return True
    return controller in rules.headquarters and (
        (row["pp_activity"] == "undermining" and victim == controller)
        or (row["pp_activity"] == "reinforcement" and victim != controller)
    )


def _action_speed(conn: sqlite3.Connection, rules: GameRules) -> dict[str, tuple[float, int]]:
    """Ta cadence par genre d'action : combien tu en fais par heure quand tu t'y mets.

    Une session est une suite d'actions du même genre espacées de moins de `bounty_idle_minutes` ; la cadence
    d'une session est son nombre d'actions divisé par sa durée, et ce qui est retenu est la médiane. Les
    sessions qui n'ont rien payé sont écartées : elles décrivent autre chose (mode Opération pour les kills,
    scans muets pour les vaisseaux). Mesuré le 22 septembre 2026 : 143 holo-écrans à l'heure, 19 meurtres,
    12 scans de liaison."""
    idle = timedelta(minutes=rules.verification.bounty_idle_minutes)
    runs: dict[str, list[list[tuple[datetime, int]]]] = {}
    for row in repo.handin_times(conn):
        kind = str(row["kind"])
        if kind == "power_kill":
            continue  # compté plus bas avec les primes d'agents : c'est la même activité
        moment = parse_timestamp(str(row["handed_at"]))
        sessions = runs.setdefault(kind, [])
        if sessions and sessions[-1] and moment - sessions[-1][-1][0] <= idle:
            sessions[-1].append((moment, int(row["merits"] or 0)))
        else:
            sessions.append([(moment, int(row["merits"] or 0))])
    kills = {True: [], False: []}
    for row in repo.power_kills(conn):
        legacy = rules.power_kills.legacy_reward(row["killed_at"], row["game_version"])
        if _eligible_power_victim(row, rules) and (legacy or not row["murder"]):
            kills[legacy].append(parse_timestamp(row["killed_at"]))
    for moment in sorted(kills[False] or kills[True]):
        sessions = runs.setdefault("power_kill", [])
        if sessions and sessions[-1] and moment - sessions[-1][-1][0] <= idle:
            sessions[-1].append((moment, 1))
        else:
            sessions.append([(moment, 1)])
    out: dict[str, tuple[float, int]] = {}
    for kind, sessions in runs.items():
        rates = []
        for session in sessions:
            span = (session[-1][0] - session[0][0]).total_seconds()
            if len(session) < 3 or span < rules.verification.bounty_min_session_seconds / 2:
                continue
            if not any(merits for _when, merits in session):
                continue  # une session qui n'a rien payé ne décrit pas cette activité
            rates.append(len(session) / (span / 3600.0))
        if rates:
            out[kind] = (round(median(rates), 1), len(rates))
    return out


def _power_kill_merits(
    rows: Sequence[sqlite3.Row], rules: GameRules
) -> tuple[dict[str, tuple[float, int]], frozenset[str]]:
    """Ce que paie le kill d'un vaisseau de puissance, par type de cible : médiane de tes kills.

    Ce ne sont pas des primes ordinaires : la récompense en crédits (100 à 1 200) n'explique rien,
    seuls les mérites comptent (mesuré le 22 septembre 2026, 20 kills). En déstabilisation, le kill est un meurtre et
    son montant comprend le crime."""
    set(rules.headquarters)
    samples: dict[str, dict[bool, list[int]]] = {}
    for row in rows:
        if not _eligible_power_victim(row, rules) or row["murder"]:
            continue
        legacy = rules.power_kills.legacy_reward(row["killed_at"], row["game_version"])
        samples.setdefault(str(row["pp_activity"] or ""), {}).setdefault(legacy, []).append(int(row["merits"]))
    selected = {target: eras.get(False) or eras[True] for target, eras in samples.items()}
    return {t: (round(median(v), 1), len(v)) for t, v in selected.items()}, frozenset(
        t for t, e in samples.items() if False in e
    )


def _power_kill_units(
    rows: Sequence[sqlite3.Row], rules: GameRules
) -> tuple[
    dict[str, tuple[float, int]],
    dict[tuple[int, str], tuple[float, int]],
    tuple[float, int] | None,
    frozenset[tuple[int | None, str]],
]:
    """Estimate power-agent payout units by target type, system and effect, accounting for victim rank. Where
    appropriate, remove the crime award before normalizing by rank. The average victim rank supports estimates
    away from measured systems.
    """
    law = rules.power_kills
    set(rules.headquarters)
    samples: dict[tuple[int | None, str], dict[bool, list[float]]] = {}
    weights: dict[bool, list[int]] = {True: [], False: []}
    for row in rows:
        weight = law.weight(row["victim_rank"])
        if not _eligible_power_victim(row, rules) or weight is None:
            continue
        legacy = law.legacy_reward(row["killed_at"], row["game_version"])
        if row["murder"] and not legacy:
            continue
        unit = int(row["merits"]) / (weight + (law.crime_share if row["murder"] else 0.0))
        effect = str(row["pp_activity"] or "")
        for address in {None, row["system_address"]}:
            samples.setdefault((address, effect), {}).setdefault(legacy, []).append(unit)
        weights[legacy].append(weight)
    current = frozenset(key for key, eras in samples.items() if False in eras)
    by_target, by_system = {}, {}
    for (address, effect), eras in samples.items():
        values = eras.get(False) or eras[True]
        sample = round(median(values), 1), len(values)
        if address is None:
            by_target[effect] = sample
        else:
            by_system[address, effect] = sample
    observed = weights[False] or weights[True]
    return by_target, by_system, (round(sum(observed) / len(observed), 2), len(observed)) if observed else None, current


def _market_sales(conn: sqlite3.Connection) -> list[tuple[str, str, str, str, int, int, float, int, float | None]]:
    """Ce que tes reventes de marchandises achetées ont payé, la plus récente d'abord, et ce qu'une revente au marché
    inondé devait payer (`sales.expected_merits`, D239).

    Elles sont trop peu nombreuses pour une moyenne : la fiche les montre une à une, avec leur marge —
    c'est elle qui décide si la vente compte comme « forte marge »."""
    return _project_market_sales(repo.market_sales(conn))


def _project_market_sales(
    rows: Sequence[sqlite3.Row],
) -> list[tuple[str, str, str, str, int, int, float, int, float | None]]:
    """Preserve the historical projection, including its ambiguous zero."""
    out: list[tuple[str, str, str, str, int, int, float, int, float | None]] = []
    for row in rows:
        avg, tons, total = int(row["avg_price_paid"] or 0), int(row["tons"] or 0), int(row["total_sale"] or 0)
        if avg <= 0 or tons <= 0:
            continue
        margin = (total / tons - avg) / avg
        out.append(
            (
                str(row["sold_at"] or "")[:10],
                terms.term("commodity", row["commodity"]) if row["commodity"] else "-",
                str(row["star_system"] or "?"),
                str(row["pp_activity"] or ""),
                tons,
                total,
                margin,
                int(row["merits"] or 0),
                float(row["expected_merits"]) if row["expected_merits"] is not None else None,
            )
        )
    return out


def _native_market_sales(rows: Sequence[sqlite3.Row]) -> tuple[MarketSaleFact, ...]:
    """Keep keys, complete dates, sale/payment identities and nullable gains."""
    facts: list[MarketSaleFact] = []
    for row in rows:
        avg, tons, total = int(row["avg_price_paid"] or 0), int(row["tons"] or 0), int(row["total_sale"] or 0)
        if avg <= 0 or tons <= 0:
            continue
        facts.append(
            MarketSaleFact(
                event_id=int(row["event_id"]),
                sold_at=str(row["sold_at"] or ""),
                market_id=int(row["market_id"]) if row["market_id"] is not None else None,
                system_address=int(row["system_address"]) if row["system_address"] is not None else None,
                commodity=str(row["commodity"] or ""),
                star_system=row["star_system"],
                target=row["pp_activity"],
                tons=tons,
                total_sale=total,
                avg_price_paid=avg,
                margin=(total / tons - avg) / avg,
                merits=int(row["merits"]) if row["merits"] is not None else None,
                merits_event_id=int(row["merits_event_id"]) if row["merits_event_id"] is not None else None,
                expected_merits=float(row["expected_merits"]) if row["expected_merits"] is not None else None,
            )
        )
    return tuple(facts)


def _action_samples(conn: sqlite3.Connection) -> dict[tuple[str, str], list[tuple[str, int, int, str]]]:
    """Les actions payées, une à une, pour les genres qui se comptent à l'unité."""
    out: dict[tuple[str, str], list[tuple[str, int, int, str]]] = {}
    for row in repo.handin_details(conn, ("power_delivery", "datalink_scan")):
        key = (str(row["kind"]), str(row["pp_activity"] or ""))
        entries = out.setdefault(key, [])
        if len(entries) < 6:
            entries.append(
                (
                    str(row["star_system"] or "?"),
                    int(row["items"] or 1),
                    int(row["merits"] or 0),
                    str(row["handed_at"] or "")[:10],
                )
            )
    return out


def _donation_yield(conn: sqlite3.Connection) -> dict[str, tuple[float, int]]:
    """Ce que paie un million donné, par type de cible : médiane de tes dons payés.

    Ce sont les seules missions qui ont payé des mérites dans tes journaux ; les 201 autres (livraison,
    courrier, transport) n'en ont pas rendu un seul."""
    by_target: dict[str, list[float]] = {}
    for activity in ("undermining", "reinforcement", "acquisition"):
        for row in repo.paid_donations(conn, activity):
            amount = int(row["amount"] or 0)
            merits = int(row["merits"] or 0)
            if amount > 0 and merits > 0:
                by_target.setdefault(activity, []).append(merits / (amount / 1_000_000))
    return {target: (round(median(values), 1), len(values)) for target, values in by_target.items()}


@dataclass(frozen=True)
class LawFit:
    """Ce que tes ventes appariées et tes dons disent de la loi des mérites du minage : la partie du calibrage que le
    score et le contrôle d'une vente partagent (`calibrate`, `SaleLaw`).

    `reference` est la loi à laquelle tous les rendements se rapportent (la tienne dès `min_samples` ventes en
    Standard/Standard, celle du fichier de règles sinon), `base_key` son niveau de pénalités. `state_ratios` donne le
    rendement d'un système dans chaque état Powerplay où tu y as vendu, (système, état à la vente) -> (rendement,
    ventes) : `system_ratios` n'en garde que l'état d'aujourd'hui, celui que le score compte."""

    coefficient: float | None = None
    samples: int = 0
    note: str = ""
    reference: float | None = None
    base_key: str = STANDARD_KEY
    lots: tuple[float, ...] = ()
    last_sale_at: str | None = None
    penalties: dict[str, float] = field(default_factory=dict)
    penalty_samples: dict[str, int] = field(default_factory=dict)
    system_ratios: dict[int, float] = field(default_factory=dict)
    system_samples: dict[int, int] = field(default_factory=dict)
    stale_samples: dict[int, int] = field(default_factory=dict)
    state_ratios: dict[tuple[int, str], tuple[float, int]] = field(default_factory=dict)
    donation_rates: dict[int, float] = field(default_factory=dict)
    donation_samples: dict[int, int] = field(default_factory=dict)
    donation_ratios: dict[int, float] = field(default_factory=dict)
    donation_scale: float | None = None
    donation_scale_samples: int = 0
    # ce que l'ajustement a lu, gardé pour juger une vente sans relire la base : tes relevés de pénalités datés, tes
    # jours ciblés, ton escadron, l'état Powerplay et la faction d'aujourd'hui de chaque système où tu as vendu ou donné
    readings: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    focus: dict[tuple[int, str], tuple[bool, str | None] | bool] = field(default_factory=dict)
    squadron: dict[str, str] = field(default_factory=dict)
    systems: SystemNow = field(default_factory=dict)


def fit_law(conn: sqlite3.Connection, rules: GameRules, *, power: str | None = None) -> LawFit:
    """Ajuste la loi des mérites sur tes ventes de minerai appariées et tes dons (voir `calibrate`, qui en fait le
    calibrage du score) : la loi recalée sur tes ventes en Standard/Standard, le rendement de chaque système dans
    chaque état Powerplay où tu y as vendu, les multiplicateurs appris par couple (SSP, BFP), l'échelle des dons."""
    score_rules = rules.score
    pledged_at = repo.get_meta(conn, repo.PLEDGED_AT_META_KEY)
    readings = repo.penalty_readings(conn)
    focus_seen = repo.focus_decisions(conn, rules.focus)
    squadron = repo.squadron_state(conn)
    systems_now: SystemNow = {}
    lots: list[float] = []
    last_sale_at: str | None = None  # date de la dernière vente comptée
    observed: list[tuple[float, str | None]] = []  # (coefficient de base observé, clé de pénalités)
    by_system: dict[int, list[tuple[float, Any]]] = {}  # (coefficient observé, état à la vente), par système
    for row in conn.execute(
        "SELECT tons, total_sale, merits, s.system_address, controlling_power, powerplay_state, sold_at, rule_expects,"
        " quay_tons, backlog_tons, j.event_id AS reward_id, j.timestamp AS reward_at, j.payload AS reward_payload"
        " FROM sales AS s LEFT JOIN journal_events AS j"
        " ON j.event_id = s.merits_event_id AND j.event = 'PowerplayMerits'"
        " WHERE mined = 1 AND (station_type IS NULL OR station_type != 'FleetCarrier')"
    ):
        if row["system_address"] is not None:
            # état et faction de tout système où tu as vendu, payé ou non : `SaleLaw` en a besoin sans base
            _system_now(conn, systems_now, int(row["system_address"]))
        tons = float(row["tons"] or 0)
        if tons <= 0 or (pledged_at and row["sold_at"] < pledged_at and row["reward_id"] is None):
            continue  # vendu avant ton engagement : aucun mérite possible, rien à apprendre
        lots.append(tons)
        if row["merits"] is None or not row["total_sale"] or row["rule_expects"] == 0:
            continue
        earned_power = pledge.payment_power(conn, row, power)
        if row["reward_id"] is not None and not earned_power:
            continue
        if last_sale_at is None or str(row["sold_at"]) > last_sale_at:
            last_sale_at = str(row["sold_at"])
        activity = (
            activity_for(row["controlling_power"], row["powerplay_state"], earned_power, rules.hostile_states)
            if earned_power
            else None
        )
        if activity is not None and activity != "undermining":
            continue  # la loi apprise est celle de la sape : renforcement et acquisition ont leurs modificateurs
        bonus = rules.bonus(earned_power, activity) if activity == "undermining" else 0.0
        # vente faite un jour où le système était ciblé (ton relevé du jour, ou une proposition des compteurs que tu
        # as confirmée) : son bonus supplémentaire ne doit pas gonfler la loi apprise, il en est retiré
        if bonus and row["system_address"] is not None:
            if repo.focus_for_power(
                focus_seen.get((int(row["system_address"]), rules.focus.day(str(row["sold_at"])))), earned_power
            ):
                bonus += rules.bonus(earned_power, "focused_undermining")
        # vulnérabilité de la puissance visée à la vente de minerai (Zemina Torval : ×1,5) : retirée comme le
        # bonus, la loi apprise est celle d'une puissance qui n'y est pas vulnérable
        vulnerability = rules.vulnerability(row["controlling_power"]) if activity == "undermining" else 1.0
        vulnerability *= rules.ethos(earned_power, activity)
        # les tonnes sorties de la raffinerie à quai ou rendues après soute pleine ne paient rien : la loi et le
        # taux de chaque système s'apprennent sur les autres, sans ce que ta façon de miner a coûté
        mining = rules.mining_rules
        unpaid = 0.0 if mining.station_refined_keeps_merits else float(row["quay_tons"] or 0)
        unpaid += 0.0 if mining.full_hold_refined_keeps_merits else float(row["backlog_tons"] or 0)
        paid_share = max(0.0, tons - unpaid) / tons
        if paid_share <= 0:
            continue
        address = int(row["system_address"]) if row["system_address"] is not None else None
        faction = _system_now(conn, systems_now, address)[1] if address is not None else None
        # avantage d'escadron : le jeu l'ajoute au nombre entier de mérites de chaque gain depuis ton entrée ; la loi
        # apprise est celle d'un joueur sans avantage, il en est donc retiré, exactement (ceil(m ÷ 1,10))
        advantage = rules.merit_advantage(squadron, str(row["sold_at"]), system_faction=faction)
        estimate = _coefficient(
            score_rules,
            float(merits_before_advantage(int(row["merits"]), advantage)) / (1.0 + bonus) / vulnerability,
            float(row["total_sale"]) * paid_share,
        )
        if estimate is None:
            continue
        # l'étiquette d'un relevé fait dans l'état Powerplay de la vente, et d'aucun autre : un système promu au tick
        # change de SSP, et son relevé d'après ne dit rien de ses ventes d'avant
        key = (
            _reading_label(readings.get(address), row["powerplay_state"], str(row["sold_at"]))
            if address is not None
            else None
        )
        observed.append((estimate, key))
        if address is not None:
            by_system.setdefault(address, []).append((estimate, row["powerplay_state"]))
    standard = [value for value, key in observed if key == STANDARD_KEY]
    # La loi a une unité : le niveau sans pénalité. Elle ne se recale que sur tes ventes en Standard/Standard ; à
    # défaut, celle du fichier de règles reste, à son niveau (`merits_coefficient_penalties`), et sert de référence
    # aux rendements. L'ancien repli, la médiane de toutes tes ventes, n'avait pas d'unité : il valait 0,3384 (le
    # niveau Standard / Very High) sous une étiquette Moderate / Very High, et basculait à 0,7426 au premier relevé
    # Standard/Standard (29/09/2026).
    if len(standard) >= score_rules.min_samples:
        coefficient: float | None = round(median(standard), 6)
        note = standard_mining_note(len(standard))
        base_samples = len(standard)
        reference, base_key = coefficient, STANDARD_KEY
    else:
        coefficient, note, base_samples = None, "", 0
        reference = score_rules.merits_coefficient
        base_key = score_rules.merits_coefficient_penalties or STANDARD_KEY
    # le niveau de la loi vaut 1 par construction ; tous les autres s'apprennent sur tes ventes et tes dons
    penalty_values: dict[str, list[float]] = {}
    if reference:
        for value, key in observed:
            if key and key != base_key:
                penalty_values.setdefault(key, []).append(value / reference)
    # le rendement d'un système se mesure sur les ventes faites dans son état Powerplay d'aujourd'hui
    current: dict[int, list[float]] = {}
    stale: dict[int, int] = {}
    for address, entries in by_system.items():
        state_now = _system_now(conn, systems_now, address)[0]
        kept = [value for value, state in entries if _same_state(state, state_now)]
        if kept:
            current[address] = kept
        if len(kept) < len(entries):
            stale[address] = len(entries) - len(kept)
    system_ratios = (
        {address: round(median(values) / reference, 3) for address, values in current.items()} if reference else {}
    )
    # dons de crédits : ils portent les pénalités du système sans la vulnérabilité ; leur échelle se cale sur
    # les systèmes à la fois minés et sondés, puis ils annoncent le rendement de tout système sondé
    donations = donation_rates(conn, rules, power, focus_seen, squadron=squadron, systems=systems_now)
    scales = [system_ratios[a] / d["rate"] for a, d in donations.items() if a in system_ratios and d["rate"] > 0]
    scale = round(median(scales), 6) if scales else None
    donation_ratios = {address: round(scale * d["rate"], 3) for address, d in donations.items()} if scale else {}
    for address, value in donation_ratios.items():
        if address in current:
            continue  # tes ventes de ce système le mesurent déjà
        # les dons retenus sont ceux de l'état d'aujourd'hui : l'étiquette est celle d'un relevé fait dans cet état
        state_now = _system_now(conn, systems_now, address)[0]
        key = _reading_label(readings.get(address), state_now, donations[address]["last_at"])
        if key and key != base_key:
            penalty_values.setdefault(key, []).append(value)
    # le rendement d'un système dans chacun des états où tu y as vendu : ce qu'une vente faite dans cet état devait
    # payer
    states: dict[tuple[int, str], list[float]] = {}
    for address, entries in by_system.items():
        for value, state in entries:
            states.setdefault((address, str(state or "")), []).append(value)
    return LawFit(
        coefficient=coefficient,
        samples=base_samples,
        note=note,
        reference=reference,
        base_key=base_key,
        lots=tuple(lots),
        last_sale_at=last_sale_at,
        penalties={key: round(median(values), 3) for key, values in penalty_values.items()},
        penalty_samples={key: len(values) for key, values in penalty_values.items()},
        system_ratios=system_ratios,
        system_samples={address: len(values) for address, values in current.items()} if reference else {},
        stale_samples=stale,
        # sans arrondi : la vente médiane d'un système doit se retrouver au mérite près dans ses mérites attendus
        state_ratios=(
            {key: (median(values) / reference, len(values)) for key, values in states.items()} if reference else {}
        ),
        donation_rates={address: d["rate"] for address, d in donations.items()},
        donation_samples={address: d["donations"] for address, d in donations.items()},
        donation_ratios=donation_ratios,
        donation_scale=scale,
        donation_scale_samples=len(scales),
        readings=readings,
        focus=dict(focus_seen),
        squadron=dict(squadron),
        systems=systems_now,
    )


@dataclass(frozen=True)
class SaleTerms:
    """Ce que la loi des mérites applique à une vente faite à un instant donné dans un système : le coefficient de la
    loi, le multiplicateur de pénalités du système dans l'état où il était, l'avantage d'escadron qui valait alors."""

    coefficient: float | None
    penalty: Factor
    advantage: float = 0.0


@dataclass(frozen=True)
class SaleLaw:
    """Estimate mineral-sale merit payments using the scoring law at the time of sale. Prefer the system's measured
    yield in the same Powerplay state, then donations, observations and rules-based penalty estimates. Apply the
    squadron advantage active at sale time.
    """

    rules: GameRules
    fit: LawFit
    calibration: Calibration

    @property
    def focus(self) -> Mapping[tuple[int, str], tuple[bool, str | None] | bool]:
        """Tes jours ciblés relevés, (système, jour du jeu) -> ciblé : le bonus de la cible du jour d'une vente."""
        return self.fit.focus

    @property
    def squadron(self) -> Mapping[str, str]:
        """Ton escadron tel que l'ajustement l'a lu : l'avantage de mérites de chaque instant (`trials.Deriver`)."""
        return self.fit.squadron

    def terms(self, address: int | None, state: str | None, activity: str | None, moment: str) -> SaleTerms:
        """Les termes de la loi pour une vente faite à `moment` dans le système `address`, alors dans l'état Powerplay
        `state`, pour l'effet `activity` (déstabilisation, renforcement, acquisition ; None : inconnu)."""
        fit = self.fit
        state_now, faction = fit.systems.get(int(address), (None, None)) if address is not None else (None, None)
        advantage = self.rules.merit_advantage(fit.squadron, moment, system_faction=faction)
        context = Context(activity=activity)
        if address is not None and self.rules.penalties_apply(activity):
            ratio, samples = fit.state_ratios.get((int(address), str(state or "")), (None, 0))
            label = _reading_label(fit.readings.get(int(address)), state, moment)
            ssp, bfp = label.split(":") if label else (None, None)
            probed = _same_state(state, state_now) and int(address) in fit.donation_ratios
            context = Context(
                activity=activity,
                ssp=ssp,
                bfp=bfp,
                system_ratio=ratio,
                system_samples=samples,
                donation_ratio=fit.donation_ratios.get(int(address)) if probed else None,
                donation_samples=fit.donation_samples.get(int(address), 0) if probed else 0,
                donation_rate=fit.donation_rates.get(int(address)) if probed else None,
            )
        penalty = penalty_factor(context, self.calibration, self.rules, fit.base_key)
        return SaleTerms(fit.reference, penalty, advantage)


def sale_law(conn: sqlite3.Connection, rules: GameRules, *, power: str | None = None) -> SaleLaw:
    """La loi des mérites d'une vente (`SaleLaw`), ajustée sur tes ventes et tes dons tels que la base les connaît."""
    return law_from_fit(rules, fit_law(conn, rules, power=power))


def law_from_fit(rules: GameRules, fit: LawFit) -> SaleLaw:
    """La loi des mérites d'une vente tirée d'un ajustement déjà fait (`fit_law`) : le calibrage s'en sert sans
    refaire l'ajustement."""
    calibration = Calibration(
        merits_coefficient=fit.coefficient,
        merits_samples=fit.samples,
        coefficient_note=fit.note,
        penalties=dict(fit.penalties),
        penalty_samples=dict(fit.penalty_samples),
        donation_scale=fit.donation_scale,
        donation_scale_samples=fit.donation_scale_samples,
    )
    return SaleLaw(rules, fit, calibration)


def penalty_known(penalty: Factor, context: Context) -> bool:
    """Les pénalités d'un système sont-elles connues ? Mesurées sur tes ventes et tes dons, ou relevées dans le panneau
    du jeu au niveau sans pénalité (Standard/Standard, lu et non déduit) ; sinon indicatives, supposées ou non comptées
    (D239)."""
    if penalty.value is None:
        return False
    if penalty.source == "toi":
        return True
    return penalty.value == 1.0 and context.penalty_key == STANDARD_KEY and not context.estimated


def loop_levels(conn: sqlite3.Connection, law: SaleLaw) -> LevelOf:
    """Return system penalties, their confidence and the historical squadron advantage for Powerplay deliveries and
    resales. Use the penalty selection shared with mineral-sale estimates.
    """
    fit = law.fit

    def level(address: int, state: str | None, effect: str | None, at: str) -> SystemLevel:
        _system_now(conn, fit.systems, int(address))  # la faction et l'état d'aujourd'hui, que `terms` lit
        terms = law.terms(int(address), state, effect, at)
        if not law.rules.penalties_apply(effect):
            return SystemLevel(1.0, True, terms.advantage)
        penalty = terms.penalty
        label = _reading_label(fit.readings.get(int(address)), state, at)
        ssp, bfp = label.split(":") if label else (None, None)
        known = penalty_known(penalty, Context(activity=effect, ssp=ssp, bfp=bfp))
        value = penalty.value if penalty.value is not None else 1.0
        return SystemLevel(float(value), known, terms.advantage)

    return level


def session_fragments(
    conn: sqlite3.Connection,
    rules: GameRules,
    squadron: Mapping[str, str] | None,
    address: Any,
    started: str,
    cache: dict[tuple[int, str], str | None] | None = None,
) -> float:
    """Return the mining fragment bonus in force at the start of the session. The main benefit applies throughout
    membership. The faction benefit requires the squadron faction to have controlled the system at that time. A
    missing squadron, date or system yields zero.
    """
    if not squadron or not started or address is None:
        return 0.0
    key = (int(address), started[:10])  # la faction qui tient un système ne change qu'au tick : un relevé par jour
    if cache is not None and key in cache:
        faction = cache[key]
    else:
        faction = repo.controlling_faction_at(conn, int(address), started)
        if cache is not None:
            cache[key] = faction
    return rules.fragments_advantage(squadron, started, system_faction=faction)


@dataclass(frozen=True, slots=True)
class MiningSample:
    family: str
    rate: float
    ship: str | None = None
    tools: str | None = None
    context: str | None = None
    commodity: str | None = None
    ring_class: str | None = None


@dataclass(frozen=True, slots=True)
class LocalTripSample:
    model: str | None
    tools: str | None
    seconds: float
    measured_return: bool


@dataclass(frozen=True, slots=True)
class LocalTrip:
    seconds: float
    samples: int
    models: tuple[str, ...]
    basis: str
    measured_returns: int


def _local_trips(measures: MiningLoopMeasures, outfits: dict[int, tuple]) -> tuple[LocalTripSample, ...]:
    """Trips within one system, including sale and the return to the rings."""
    samples = []
    for loop in measures.complete():
        transit = loop.phases.get("transit", 0)
        if loop.vehicle or loop.source is None or loop.target != loop.source or transit <= 0:
            continue
        if loop.truncated_phases.intersection(("sale", "transit")):
            continue
        # Transit stops at the first docking. A mission or price search can
        # make this a different destination from the buyer of the cargo.
        sales = loop.sale_stops
        if not loop.direct_ring_sale or len(sales) != 1 or sales[0].system != loop.source:
            continue
        # Initial restocking in another system is irrelevant to a local buyer
        # with rearm. Otherwise admit only a detour observed in the same system.
        detour = 0.0
        if sales[0].rearm is not True and loop.phases.get("restock", 0):
            drone_stops = [stop for stop in loop.stops if stop.role == "drones"]
            if (
                "restock" in loop.truncated_phases
                or not drone_stops
                or any(stop.system != loop.source for stop in drone_stops)
            ):
                continue
            detour = loop.phases["restock"]
        # A return from a previous buyer in a different system cannot time a
        # local trip. Use the observed outbound duration when the return is missing.
        back = (
            loop.phases.get("return", 0) if loop.origin == loop.source and "return" not in loop.truncated_phases else 0
        )
        seconds = transit + (back or transit) + loop.phases.get("sale", 0) + detour
        fits = {outfits.get(identity) for identity in loop.sessions}
        known = next(iter(fits)) if len(fits) == 1 else None
        model, tools = known or (loop.ship if len(fits) <= 1 else None, None)
        samples.append(LocalTripSample(model.lower() if model else None, tools, seconds, back > 0))
    return tuple(samples)


def _tool_families(tools: str | None) -> frozenset[str]:
    return frozenset(key.split("_", 1)[0] for key in tools.split("+")) if tools else frozenset()


def _local_trip(history: tuple[LocalTripSample, ...], model: str | None, tools: str | None) -> LocalTrip | None:
    if not history:
        return None
    model = model.lower() if model else None
    same_model = [sample for sample in history if model and sample.model == model]
    same_tools = [sample for sample in history if tools and sample.tools == tools]
    families = _tool_families(tools)
    choices = (
        ("model_tools", [sample for sample in same_model if tools and sample.tools == tools]),
        ("same_model", same_model),
        ("same_tools", same_tools),
        ("tool_family", [sample for sample in history if families and families <= _tool_families(sample.tools)]),
        ("local_fleet", history),
    )
    basis, selected = next((basis, samples) for basis, samples in choices if samples)
    return LocalTrip(
        median(sample.seconds for sample in selected),
        len(selected),
        tuple(sorted({sample.model for sample in selected if sample.model})),
        basis,
        sum(sample.measured_return for sample in selected),
    )


def _physical_mining(context: ship_roles.RoleEvaluationContext | None) -> bool:
    return bool(context and (context.fleet_ship or context.role.mode in ("follow_latest", "pinned")))


def _mining_rates(
    history: tuple[MiningSample, ...],
    rules: GameRules,
    current_ship: str | None,
    current_tools: str | None,
    *,
    fleet_option: bool = False,
) -> dict[str, Any]:
    """Project physical working rates from a shared set of quality-controlled sessions."""
    score_rules = rules.score
    if fleet_option and current_ship:
        current_ship = current_ship.lower()
    rates: dict[str, list[float]] = {}
    ship_rates: dict[str, list[float]] = {}
    context_rates: dict[str, list[float]] = {}  # hotspot / plain, tous vaisseaux
    context_ship_rates: dict[str, list[float]] = {}  # hotspot / plain, vaisseau courant
    ship_context: dict[tuple[str | None, str], list[float]] = {}  # (vaisseau, contexte) -> débits
    hotspot_sessions: list[tuple[float, str, str | None, bool]] = []
    plain_sessions: list[tuple[float, str, str | None, bool]] = []
    # A same-model measurement takes priority over a cross-hull reference.
    # Old session signatures establish the cutter family and size, not its count.
    own_tools = sum(
        row.family == "asteroid" and row.tools == current_tools and row.ship == current_ship for row in history
    )
    prefer_hull = fleet_option and current_tools and own_tools >= score_rules.min_samples
    basis = None
    donors = ()
    exact = {current_tools} if current_tools else set()
    if fleet_option and current_tools:
        known = [row for row in history if row.family == "asteroid"]
        own_families = _tool_families(current_tools)
        families = {row.tools for row in known if row.tools and _tool_families(row.tools) == own_families}
        if prefer_hull:
            basis = "model_tools"
        elif sum(row.tools == current_tools for row in known) >= score_rules.min_samples:
            basis = "same_tools"
        elif sum(row.tools in families for row in known) >= score_rules.min_samples:
            basis, exact = "tool_family", families
        elif any(row.tools == current_tools for row in known):
            basis = "sparse_same_tools"
        elif families:
            basis, exact = "sparse_tool_family", families
        else:
            basis = "mixed_sessions" if known else "no_sessions"
        compared = [row for row in known if row.tools in exact and (not prefer_hull or row.ship == current_ship)]
        donors = tuple(sorted({row.ship for row in (known if basis == "mixed_sessions" else compared) if row.ship}))
        if compared:
            # Keep the same physical evidence all the way through hotspot and
            # commodity fallbacks. A single conventional-laser trip is stronger
            # evidence of that fit than dozens of trips with a volley repeater.
            history = (*compared, *(row for row in history if row.family != "asteroid"))
    elif fleet_option:
        basis = "vehicle_sessions" if any(row.family == "planetary" for row in history) else "no_sessions"
    for row in history:
        family, rate = row.family, row.rate
        rates.setdefault(family, []).append(rate)
        mine = family == "planetary" or (
            row.tools in exact and (not prefer_hull or current_ship == row.ship)
            if current_tools
            else current_ship is not None and row.ship == current_ship
        )
        if mine:
            ship_rates.setdefault(family, []).append(rate)
        if family != "asteroid":
            continue
        context = row.context
        context_rates.setdefault(context, []).append(rate)
        ship_context.setdefault((row.ship, context), []).append(rate)
        if mine:
            context_ship_rates.setdefault(context, []).append(rate)
        if row.commodity is not None:
            session = (rate, row.commodity, row.ring_class, mine)
            (hotspot_sessions if context == "hotspot" else plain_sessions).append(session)
    # le débit de ton vaisseau courant dès qu'il a assez de sessions, sinon tous vaisseaux confondus
    chosen = {
        family: (ship_rates[family] if len(ship_rates.get(family, [])) >= score_rules.min_samples else values)
        for family, values in rates.items()
    }
    tons_per_hour = {family: round(median(values), 1) for family, values in chosen.items()}
    samples = {family: len(values) for family, values in chosen.items()}
    ship_used = current_ship if any(chosen[f] is ship_rates.get(f) for f in chosen) else None
    if fleet_option and basis in ("mixed_sessions", "no_sessions"):
        ship_used = None
    comparable_sessions = len(ship_rates.get("asteroid", ()))
    context_rate: dict[str, float] = {}
    context_samples: dict[str, int] = {}
    context_ship: dict[str, str | None] = {}
    for context, values in context_rates.items():
        own = context_ship_rates.get(context, [])
        other = context_ship_rates.get("plain" if context == "hotspot" else "hotspot", [])
        if len(own) >= score_rules.min_samples:
            picked, ship = own, current_ship
        elif len(other) >= score_rules.min_samples:
            continue  # ton vaisseau a mesuré l'autre contexte : la part des règles vaut mieux que d'autres vaisseaux
        else:
            picked, ship = values, None
        context_rate[context] = round(median(picked), 1)
        context_samples[context] = len(picked)
        context_ship[context] = ship
    # Compare plain-ring and hotspot throughput on the same ship. When no ship has measurements in both contexts,
    # use the configured plain_rate_share with the hotspot rate.
    shares = [
        median(ship_context.get((ship, "plain"), [])) / median(values)
        for (ship, context), values in ship_context.items()
        if context == "hotspot"
        and len(values) >= score_rules.min_samples
        and len(ship_context.get((ship, "plain"), [])) >= score_rules.min_samples
        and median(values) > 0
    ]
    plain_share = round(median(shares), 3) if shares else None
    if "hotspot" in context_rate and "plain" in context_rate:
        if plain_share is not None:
            context_rate["plain"] = round(context_rate["hotspot"] * plain_share, 1)
        else:
            for table in (context_rate, context_samples, context_ship):
                table.pop("plain", None)
    # Use the off-hotspot prevalence of the commodity mined in the sessions underlying the reference rate.
    # Prefer sufficient measured off-hotspot sessions. Otherwise use the rules-based off-hotspot share for the
    # commodity observed in hotspot sessions.
    if "plain" in context_rate and context_samples.get("plain", 0) >= score_rules.min_samples:
        ship, founding = context_ship.get("plain"), plain_sessions
    else:
        ship, founding = context_ship.get("hotspot"), hotspot_sessions
    presences = [
        presence
        for _rate, main, klass, mine in founding
        if ship is None or mine
        if (presence := rules.frequency_of(main, klass))  # inconnue (ou nulle) : ne fonde rien
    ]
    plain_presence = round(median(presences), 4) if len(presences) >= score_rules.min_samples else None
    presence_samples = len(presences) if plain_presence is not None else 0
    if plain_presence is None:
        # tes sessions ne disent pas la présence de ce qu'elles minaient : celle du fichier de règles (D200), sans quoi
        # une cible rare garde le débit entier et une cible fréquente passe devant une mieux payée à débit égal
        plain_presence = score_rules.plain_presence
    return dict(
        mining_rate_basis=basis,
        mining_rate_models=donors,
        tons_per_hour=tons_per_hour,
        session_samples=samples,
        ship=ship_used,
        tools=current_tools,
        tools_samples=comparable_sessions,
        hotspot_rate=context_rate.get("hotspot"),
        hotspot_rate_samples=context_samples.get("hotspot", 0),
        hotspot_rate_ship=context_ship.get("hotspot"),
        plain_rate=context_rate.get("plain"),
        plain_share=plain_share,
        plain_share_ships=len(shares),
        plain_rate_samples=context_samples.get("plain", 0),
        plain_rate_ship=context_ship.get("plain"),
        hotspot_sessions=tuple(hotspot_sessions),
        plain_sessions=tuple(plain_sessions),
        plain_presence=plain_presence,
        plain_presence_samples=presence_samples,
    )


def calibrate(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    power: str | None = None,
    mining_context: ship_roles.RoleEvaluationContext | None = None,
    include_market_facts: bool = True,
) -> Calibration:
    """Médianes de tes sessions (t/h par famille), de tes lots, du coefficient de mérites et des pénalités.

    La loi apprise est celle d'un joueur sans avantage, au niveau sans pénalité : de chaque vente sont retirés le bonus
    de ta puissance (ciblé compris le jour relevé), la vulnérabilité de la puissance visée et l'avantage d'escadron
    (`GameRules.merit_advantage`, depuis ton entrée, retrouvé exactement par `merits_before_advantage`). Elle ne se
    recale que sur `min_samples` ventes faites sous un relevé Standard/Standard ; sinon la loi du fichier de règles
    reste, à son niveau, et tes ventes ne donnent que des rendements rapportés à elle. Une vente ne prend l'étiquette
    d'un relevé de pénalités que s'il a été fait dans son état Powerplay, et le rendement d'un système se mesure sur
    les ventes faites dans son état d'aujourd'hui. Cette partie-là est `fit_law`, que le contrôle d'une vente partage
    (`SaleLaw`)."""
    reader = getattr(conn, "_guide_calibration", None)
    if reader is not None and conn.in_transaction:
        return reader.read(conn, rules, power, mining_context, include_market_facts, _calibrate)
    return _calibrate(conn, rules, power, mining_context, include_market_facts)


def _calibrate(
    conn: sqlite3.Connection,
    rules: GameRules,
    power: str | None,
    mining_context: ship_roles.RoleEvaluationContext | None,
    include_market_facts: bool,
) -> Calibration:
    score_rules = rules.score
    current_ship = (
        repo.get_meta(conn, repo.SHIP_META_KEY) if mining_context is None else mining_context.role.field("model").value
    )
    current_tools = (
        (repo.get_meta(conn, repo.TOOLS_META_KEY) or None)
        if mining_context is None
        else mining_context.role.field("tools").value
    )
    history = []
    last_session_at = None
    ring_classes: dict[tuple[int, str], str | None] = {}  # classe de chaque anneau miné, lue une fois
    squadron = repo.squadron_state(conn)
    factions: dict[tuple[int, str], str | None] = {}  # faction qui tenait chaque système à chaque session
    neutralized = 0
    rhino_rows: list[sqlite3.Row] = []  # tes sorties mesurées du Rhino, en trois temps (`trials.rhino_work`)
    sortie_seconds: dict[str, int] = {}
    fit = fit_law(conn, rules, power=power)
    loop_measures = measure_loops(conn, rules, loop_levels(conn, law_from_fit(rules, fit)))
    history_by_method = loop_measures.mining.extraction_history
    if history_by_method is None:
        history_by_method = mining_attribution.measured_history(conn, repo.mining_loop_sessions(conn), rules)
    for row in repo.mining_session_timings(
        conn,
        " WHERE s.tons > 0 AND (s.duration_s >= ? OR s.vehicle IS NOT NULL)",
        (score_rules.min_session_seconds,),
        ring_signals=True,
    ):
        started = str(row["started_at"] or "")
        launch = row["vehicle_launched_at"]
        if launch:
            rhino_rows.append(row)
            sortie_seconds[launch] = sortie_seconds.get(launch, 0) + row["duration_s"]
        if row["duration_s"] <= 0 or row["duration_s"] < score_rules.min_session_seconds:
            continue
        rate = float(row["tons"]) / (float(row["duration_s"]) / 3600.0)
        if row["vehicle"]:
            # Ground sessions use rig collections. A short exploratory outing does not establish a rate.
            if row["rigs"] is None:
                continue
            if whole_sortie_measured(row):
                history.append(MiningSample("planetary", rate))
                if launch is None:
                    rhino_rows.append(row)
            if started and (last_session_at is None or started > last_session_at):
                last_session_at = started
            continue
        method = history_by_method.session_methods.get(row["session_id"])
        if method is None:
            continue
        family = FAMILY_OF_METHOD[method]
        # l'avantage d'escadron sur les fragments, là et quand il valait (le principal partout, celui de faction dans
        # les systèmes de la faction de l'escadron, ceux de la période de la session) : le débit appris est celui d'un
        # joueur sans avantage, que le score rend là où il vaut (`candidates.squadron_effects`)
        fragments = session_fragments(conn, rules, squadron, row["system_address"], started, factions)
        if fragments > 0:
            rate /= 1.0 + fragments
            neutralized += 1
        if started and (last_session_at is None or started > last_session_at):
            last_session_at = started
        if family in SEPARATE_ASTEROID_METHODS:
            history.append(MiningSample(family, rate, row["ship"], row["tools"]))
            continue
        signals = row["signals"] if row["signals"] is not None else _body_signals(conn, row)
        context = "hotspot" if _session_in_hotspot(row["refined"], signals) else "plain"
        main = _main_refined(row["refined"])
        place = (int(row["system_address"]), str(row["body_name"])) if row["system_address"] is not None else None
        if main is not None and place is not None and place not in ring_classes:
            ring_classes[place] = _ring_class(conn, *place) if row["body_name"] else None
        history.append(MiningSample(family, rate, row["ship"], row["tools"], context, main, ring_classes.get(place)))
    rhino_rows = [
        r
        for r in rhino_rows
        if sortie_seconds.get(r["vehicle_launched_at"], r["duration_s"]) >= score_rules.min_session_seconds
    ]
    baskets = _basket_ratios(conn)
    laser_sales = json.dumps(sorted(history_by_method.laser.sale_ids))
    laser_baskets = _basket_ratios(conn, sale_ids=laser_sales) if history_by_method.laser.sale_ids else []
    laser_loop_shares = []
    loop_shares: list[float] = []
    outfits = {}
    for row in conn.execute(
        "SELECT s.session_id,s.ship,s.tools,s.duration_s,MAX(v.loop_s) AS loop_s,"
        " MAX(CASE WHEN v.sale_id IN (SELECT value FROM json_each(?)) THEN v.loop_s END) AS laser_loop_s"
        " FROM mining_sessions s"
        " LEFT JOIN sales v ON v.session_id=s.session_id AND v.merits IS NOT NULL AND v.loop_s>=60"
        " GROUP BY s.session_id",
        (json.dumps(sorted(history_by_method.laser.timed_sale_ids)),),
    ):
        outfits[row["session_id"]] = (row["ship"], row["tools"])
        if row["loop_s"] and row["duration_s"] and row["duration_s"] > 0:
            loop_shares.append(min(1.0, float(row["duration_s"]) / float(row["loop_s"])))
            if row["laser_loop_s"]:
                laser_loop_shares.append(min(1.0, float(row["duration_s"]) / float(row["laser_loop_s"])))
    gains, gain_samples = _hotspot_gains(conn, rules)
    (
        bounty_rates,
        bounty_samples,
        bounty_targets,
        bounty_target_samples,
        bounty_per_hour,
        bounty_hours,
        bounty_site_speeds,
        bounty_site_samples,
    ) = _bounty_rates(conn, rules)
    (
        handin_rates,
        handin_samples,
        handin_kind_rates,
        handin_kind_samples,
        handin_per_item,
        handin_action_yield,
    ) = _handin_rates(conn, rules)
    paid_kills = repo.power_kills(conn)
    power_units, power_units_here, power_weight, modern_kill_units = _power_kill_units(paid_kills, rules)
    kill_merits, modern_kill_rewards = _power_kill_merits(paid_kills, rules)
    # une livraison de marchandises Powerplay se compte à l'unité, et seules comptent celles qui s'accordent entre
    # elles : la prime d'une assignation tombée au même instant n'entre pas dans ce que vaut une unité. Celle d'un
    # système se lit effet par effet dans `loop_measures.deliveries` ; la moyenne de la table des remises, primes
    # d'assignation et effets mêlés, n'y sert pas
    # chaque livraison et chaque revente ramenée des pénalités de son système, celles du minerai (D239)
    action_yield_here = {
        key: value for key, value in _action_yield_by_system(conn, rules).items() if key[0] != DELIVERY_KIND
    }
    for effect, value in loop_measures.delivery_by_effect.items():
        handin_action_yield[(DELIVERY_KIND, effect)] = (value.per_unit, value.units, value.deliveries)
    market_rows = repo.market_sales(conn)
    # The Rules screen uses the dated rarity evidence for each personal sale.
    # Destination scoring uses the measured yields and the ordinary sale rows.
    market_facts = (
        MarketRarityReader(repo.MarketSnapshotSource(conn), rarity_items).resolve_many(
            _native_market_sales(market_rows)
        )
        if include_market_facts
        else ()
    )
    local_trips = _local_trips(loop_measures.mining, outfits)
    physical = _physical_mining(mining_context)
    return Calibration(
        **_mining_rates(
            tuple(history),
            rules,
            current_ship,
            current_tools,
            fleet_option=physical,
        ),
        mining_history=tuple(history),
        laser_basket=(round(median(laser_baskets), 3) if laser_baskets else None, len(laser_baskets)),
        laser_loop=(round(median(laser_loop_shares), 3) if laser_loop_shares else None, len(laser_loop_shares)),
        local_trip_history=local_trips,
        local_trip=_local_trip(local_trips, current_ship, current_tools) if physical else None,
        merits_coefficient=fit.coefficient,
        merits_samples=fit.samples,
        coefficient_note=fit.note,
        lot_tons=round(median(fit.lots), 1) if fit.lots else None,
        lot_samples=len(fit.lots),
        loop_share=round(median(loop_shares), 3) if loop_shares else None,
        loop_samples=len(loop_shares),
        rhino=rhino_work(rhino_rows),
        rhino_sortie_per_rig=whole_sortie_rate_per_rig(rhino_rows),
        hotspot_gain=gains,
        hotspot_samples=gain_samples,
        bounty_rates=bounty_rates,
        bounty_samples=bounty_samples,
        bounty_rate_by_target=bounty_targets,
        bounty_target_samples=bounty_target_samples,
        bounty_credits_per_hour=bounty_per_hour,
        bounty_hour_samples=bounty_hours,
        bounty_speed_by_site=bounty_site_speeds,
        bounty_site_samples=bounty_site_samples,
        handin_rates=handin_rates,
        handin_samples=handin_samples,
        handin_rate_by_kind=handin_kind_rates,
        handin_kind_samples=handin_kind_samples,
        handin_per_item=handin_per_item,
        action_yield=handin_action_yield,
        donation_yield=_donation_yield(conn),
        action_samples=_action_samples(conn),
        market_sales=_project_market_sales(market_rows),
        market_sale_facts=market_facts,
        comparison_fingerprint=mining_context.fingerprint if mining_context is not None else None,
        power_kill_merits=kill_merits,
        modern_kill_rewards=modern_kill_rewards,
        power_kill_units=power_units,
        power_kill_units_by_system=power_units_here,
        power_kill_weight=power_weight,
        modern_kill_units=modern_kill_units,
        action_speed=_action_speed(conn, rules),
        action_yield_by_system=action_yield_here,
        loops=loop_measures,
        system_ratios=dict(fit.system_ratios),
        system_samples=dict(fit.system_samples),
        stale_samples=dict(fit.stale_samples),
        penalties=dict(fit.penalties),
        penalty_samples=dict(fit.penalty_samples),
        last_session_at=last_session_at,
        last_sale_at=fit.last_sale_at,
        fragments_sessions=neutralized,
        basket_ratio=round(median(baskets), 3) if baskets else None,
        basket_samples=len(baskets),
        donation_rates=dict(fit.donation_rates),
        donation_samples=dict(fit.donation_samples),
        donation_ratios=dict(fit.donation_ratios),
        donation_scale=fit.donation_scale,
        donation_scale_samples=fit.donation_scale_samples,
    )


def fleet_calibrations(
    conn: sqlite3.Connection,
    rules: GameRules,
    contexts: Sequence[ship_roles.RoleEvaluationContext],
    *,
    power: str | None = None,
    base: Calibration | None = None,
) -> dict[str, Calibration]:
    """Read the player's observations once; reuse each physical throughput projection."""
    if not contexts:
        return {}
    shared = base if base is not None else calibrate(conn, rules, power=power)
    rates = {}
    result = {}
    for context in contexts:
        model, tools = context.role.field("model").value, context.role.field("tools").value
        physical = _physical_mining(context)
        key = (model, tools, physical)
        if key not in rates:
            rates[key] = _mining_rates(shared.mining_history, rules, model, tools, fleet_option=physical)
            rates[key]["local_trip"] = _local_trip(shared.local_trip_history, model, tools) if physical else None
        result[context.fingerprint] = replace(shared, **rates[key], comparison_fingerprint=context.fingerprint)
    return result


def _main_refined(refined_json: str | None) -> str | None:
    """La marchandise la plus raffinée d'une session (la clé, « platinum »), ou None."""
    if not refined_json:
        return None
    try:
        refined = json.loads(refined_json)
    except ValueError:
        return None
    if not isinstance(refined, dict) or not refined:
        return None
    return str(max(refined.items(), key=lambda kv: (float(kv[1] or 0), kv[0]))[0])


def unmeasured_methods(calibration: Calibration, rules: GameRules) -> frozenset[str]:
    """Les méthodes dont aucun débit n'est connu, ni par tes sessions ni par le fichier de règles : leurs options
    passent après celles qui se chiffrent (`candidates._option_rank`), comme un appui chiffré passe devant un appui sans
    score (D200). Le cœur, tant que tes sessions n'en ont pas ouvert assez (`FAMILY_OF_METHOD`) ; le sol, tant que tes
    sorties du Rhino n'en donnent pas de médiane (l'appelant le rend quand tes sorties le mesurent sur place) ; les
    astéroïdes ont toujours le débit de tes sessions ou de leur contexte."""
    out: set[str] = set()
    for method in (*SEPARATE_ASTEROID_METHODS, "planetary"):
        family = FAMILY_OF_METHOD[method]
        measured = family in calibration.tons_per_hour
        rated = measured and calibration.session_samples.get(family, 0) >= rules.score.min_samples
        if not rated and family not in rules.score.tons_per_hour:
            out.add(method)
    return frozenset(out)


def _session_in_hotspot(refined_json: str | None, signals_json: str | None) -> bool:
    """Vrai si la marchandise principale raffinée pendant la session est en hotspot sur son anneau."""
    if not signals_json:
        return False
    main = _main_refined(refined_json)
    try:
        signals = json.loads(signals_json)
    except ValueError:
        return False
    return main is not None and isinstance(signals, dict) and main in signals


def _basket_ratios(conn: sqlite3.Connection, *, sale_ids: str | None = None) -> list[float]:
    """Par site vendu (au moins deux marchandises appariées) : mérites par tonne de tout ce qui a été vendu,
    rapportés à ceux de la marchandise la mieux payée ; ce que vaut vraiment une soute par rapport à sa
    meilleure marchandise."""
    ratios: list[float] = []
    restriction = " AND sale_id IN (SELECT value FROM json_each(?))" if sale_ids is not None else ""
    for row in conn.execute(
        "SELECT SUM(merits) AS merits, SUM(tons) AS tons, MAX(merits_per_ton) AS best,"
        " COUNT(DISTINCT commodity) AS kinds FROM sales WHERE mined = 1 AND merits IS NOT NULL"
        " AND merits_per_ton IS NOT NULL AND (station_type IS NULL OR station_type != 'FleetCarrier')"
        " AND system_address IS NOT NULL" + restriction + " GROUP BY system_address",
        (sale_ids,) if sale_ids is not None else (),
    ):
        if int(row["kinds"] or 0) < 2 or not row["tons"] or not row["best"]:
            continue
        ratios.append(min(1.0, float(row["merits"]) / float(row["tons"]) / float(row["best"])))
    return ratios


def _hotspot_gains(conn: sqlite3.Connection, rules: GameRules) -> tuple[dict[str, float], dict[str, int]]:
    """Leave calibration unavailable until distinct-asteroid evidence is supported.

    Prospecting events can revisit the same asteroid. Even complete event
    readings cannot establish the distinct-asteroid sample required by
    ``prospect_min_asteroids`` or a position inside an individual hotspot.
    Temporarily withhold learned gains without reading their input documents;
    independent priors and measured sales keep their existing owners.
    """
    return {}, {}


def _ring_class(conn: sqlite3.Connection, system_address: int, ring_name: str) -> str | None:
    """Classe d'un anneau d'après `body_rings` (la planète dont le nom précède celui de l'anneau)."""
    for row in conn.execute("SELECT body_name, rings FROM body_rings WHERE system_address = ?", (system_address,)):
        if not row["body_name"] or not ring_name.startswith(str(row["body_name"])):
            continue
        try:
            rings = json.loads(row["rings"])
        except ValueError:
            continue
        for ring in rings if isinstance(rings, list) else []:
            if isinstance(ring, dict) and ring.get("name") == ring_name:
                return normalize_ring_class(ring.get("class"))
    return None


def _coefficient(rules: ScoreRules, merits: float, sale: float) -> float | None:
    """Coefficient de la formule des règles qui reproduirait cette vente (inverse de `merits_of_sale`)."""
    if rules.merits_formula == "sqrt":
        return merits / math.sqrt(sale) if sale > 0 else None
    if rules.merits_formula == "linear":
        return merits * 1000.0 / sale if sale > 0 else None
    return None


def standard_mining_note(count: int) -> str:
    """Canonical wording retained in saved calibrations for sales at the baseline penalty levels."""
    return f"recalée sur {count} vente(s) en pénalités Standard/Standard"


def law_text(rules: ScoreRules, activity: str | None) -> str:
    """« loi mesurée en acquisition : 0,752 mérite pour 1 000 cr, le 02/10/2026 (fichier de règles) » : la loi propre à
    un effet, telle que le score et la fiche la citent ; chaîne vide sans loi propre."""
    own = rules.effect_law(activity)
    if own is None:
        return ""
    when = ""
    if rules.acquisition_measured_at:
        try:
            when = prose.text(
                N_(", le {0}"), prose.owned(Date(datetime.fromisoformat(rules.acquisition_measured_at), local=False))
            )
        except ValueError:
            when = prose.text(N_(", le {0}"), prose.native(rules.acquisition_measured_at, ""))
    number = prose.legacy_decimal_replace(prose.native(own, "g"), ".", ",")
    return prose.plural_text(
        Nn_(
            "loi mesurée en {0} : {1} mérite pour 1 000 cr{2} (fichier de règles)",
            "loi mesurée en {0} : {1} mérite pour 1 000 cr{2} (fichier de règles)",
        ),
        lambda: own,
        prose.native(effect_word(activity), ""),
        prose.native(number, ""),
        prose.native(when, ""),
    )


def rare_trade_estimate(
    rules: GameRules,
    *,
    quantity: int,
    purchase_price: float,
    sale_price: float,
    effect: str,
    power: str,
    squadron_bonus: float | None = None,
) -> dict[str, Any] | None:
    """Compare two explicitly hypothetical rare-trade bases, without rounding.

    This is neither a payment prediction with guaranteed bounds nor a mining
    tariff. Eligibility and dated quotes belong to the calling forecast owner.
    """
    rule = rules.score.rare_trade
    if (
        rule is None
        or effect not in ("acquisition", "reinforcement")
        or not isinstance(power, str)
        or not power.strip()
    ):
        return None
    if type(quantity) is not int or quantity <= 0:
        return None
    try:
        values = (purchase_price, sale_price) + (() if squadron_bonus is None else (squadron_bonus,))
        valid = all(type(value) in (int, float) and math.isfinite(value) and value >= 0 for value in values)
    except OverflowError:
        valid = False
    if not valid or sale_price <= 0:
        return None
    effect_factor = 1.0 + rules.bonus(power, effect)
    ethos_factor = rules.ethos(power, effect, "sell_rare_goods")
    squadron_factor = 1.0 + (squadron_bonus if squadron_bonus is not None else 0.0)
    try:
        factor = effect_factor * ethos_factor * squadron_factor
        proceeds = quantity * sale_price
        profit = quantity * max(sale_price - purchase_price, 0.0)
        merits = [profit / rule.credits_per_merit * factor, proceeds / rule.credits_per_merit * factor]
    except OverflowError:
        return None
    if not all(math.isfinite(value) and value >= 0 for value in (*merits, proceeds, profit, factor)):
        return None
    return {
        "kind": "community_two_basis_model",
        "confidence": "C",
        "merits": merits,
        "profit_credits": profit,
        "sale_proceeds": proceeds,
        "credits_per_merit": rule.credits_per_merit,
        "source": rule.source,
        "source_date": rule.source_date,
        "reviewed_at": rule.reviewed_at,
        "effect": effect,
        "effect_factor": effect_factor,
        "ethos_factor": ethos_factor,
        "squadron_factor": squadron_factor,
        "squadron_bonus_known": squadron_bonus is not None,
        "assumptions": [
            "community_rare_coefficient",
            "profit_or_proceeds_basis",
            "ethos_reference_table",
            *(["squadron_bonus_not_included"] if squadron_bonus is None else []),
            *(["variable_defence_modifiers_not_included"] if effect == "reinforcement" else []),
        ],
    }


def merits_of_sale(rules: ScoreRules, coefficient: float, sale: float) -> float:
    """Mérites d'une transaction de montant `sale` selon la formule des règles."""
    if rules.merits_formula == "sqrt":
        value = coefficient * math.sqrt(max(sale, 0.0))
    elif rules.merits_formula == "linear":
        value = coefficient * sale / 1000.0
    else:
        raise ValueError(f"formule de mérites inconnue : {rules.merits_formula!r}")
    if rules.merits_rounding == 1:
        value = math.floor(value)
    elif rules.merits_rounding and rules.merits_rounding > 1:
        value = round(value / rules.merits_rounding) * rules.merits_rounding
    return float(value)


def merits_per_ton(rules: ScoreRules, coefficient: float, price: float, lot_tons: float) -> float:
    """Mérites par tonne quand on vend par lots de `lot_tons` à `price` crédits la tonne."""
    lot = max(lot_tons, 1.0)
    return merits_of_sale(rules, coefficient, lot * price) / lot


def option_merits_per_ton(
    price: int | float | None,
    calibration: Calibration,
    rules: GameRules,
    bonus: float = 0.0,
    vulnerability: float = 1.0,
    activity: str | None = None,
    *,
    precision: int = 1,
) -> float | None:
    """Mérites par tonne estimés pour vendre `price` cr/t par lots calibrés, bonus et vulnérabilité de la puissance
    visée compris, pénalités non comptées.

    Mêmes facteurs que le score (coefficient et lot recalés sur tes ventes dès `min_samples`, sinon règles ; en
    acquisition, la loi mesurée de l'effet, `ScoreRules.effect_law`, bonus d'effet compris) ; sert à comparer les
    options d'un même système entre elles.
    """
    if not price:
        return None
    score_rules = rules.score
    if calibration.lot_tons is not None and calibration.lot_samples >= score_rules.min_samples:
        lot = calibration.lot_tons
    else:
        lot = score_rules.sale_lot_tons
    own = score_rules.effect_law(activity)
    if own is not None:
        coefficient: float | None = own
        bonus = 0.0  # la loi mesurée de l'effet porte déjà son bonus
    elif calibration.merits_coefficient is not None and calibration.merits_samples >= score_rules.min_samples:
        coefficient = calibration.merits_coefficient
    else:
        coefficient = score_rules.merits_coefficient
    if not lot or coefficient is None:
        return None
    return round(merits_per_ton(score_rules, coefficient, float(price), lot) * (1.0 + bonus) * vulnerability, precision)


def coefficient_base(calibration: Calibration, rules: GameRules) -> str:
    """Niveau de pénalités (« ssp:bfp ») que porte le coefficient de la loi utilisé par le score : Standard/Standard
    quand il est recalé sur tes ventes (il ne l'est que sur des ventes de ce niveau), celui où la loi des règles a été
    mesurée sinon. Tes rendements par système et tes multiplicateurs par couple se rapportent à ce niveau."""
    if calibration.merits_coefficient is not None and calibration.merits_samples >= rules.score.min_samples:
        return STANDARD_KEY
    return rules.score.merits_coefficient_penalties or STANDARD_KEY


def vulnerability_text(context: Context) -> str:
    """« vulnérabilité de Zemina Torval à la vente de minerai ×1,5 », ou chaîne vide sans vulnérabilité."""
    if context.vulnerability == 1.0:
        return ""
    target = context.target_power or prose.text(N_("la puissance visée"))
    return prose.legacy_decimal_replace(
        prose.text(
            N_("vulnérabilité de {0} à la vente de minerai ×{1}"),
            prose.native(target, ""),
            prose.native(context.vulnerability, "g"),
        ),
        ".",
        ",",
    )


def ethos_text(context: Context) -> str:
    """« éthos de ta puissance pour la vente de minerai ×1,5 », ou chaîne vide sans éthos."""
    if context.ethos == 1.0:
        return ""
    return prose.legacy_decimal_replace(
        prose.text(N_("éthos de ta puissance pour la vente de minerai ×{0}"), prose.native(context.ethos, "g")),
        ".",
        ",",
    )


def penalties_out_of_scope(
    context: Context, calibration: Calibration, rules: GameRules, base: str | None = None
) -> Factor:
    """Hors déstabilisation, SSP et BFP ne pèsent pas (`[score.penalties] effects`) : la loi, si le fichier de règles la
    donne à un niveau pénalisé, est ramenée au niveau sans pénalité, SSP et BFP Standard. Rien de relevé ni de deviné
    ici n'y entre ; la provenance reste celle du fichier de règles (décision 4, probable pour l'effet)."""
    word = effect_word(context.activity)
    head = prose.term_text(
        N_("pénalités de déstabilisation : sans objet ici ({0})"),
        N_("pénalités de {1} : sans objet ici ({0})"),
        prose.native(word, ""),
        bindings=(("effect", "undermining"),),
    )
    neutral = Context(activity="undermining", ssp="standard", bfp="standard")
    level = _penalty_level(neutral, calibration, rules, base)
    if level.value is None or level.value == 1.0:
        return Factor(1.0, "règles", head)
    return Factor(
        level.value,
        "règles",
        prose.text(
            N_("{0} ; loi ramenée au niveau sans pénalité ({1})"),
            prose.native(head, ""),
            prose.native(level.detail, ""),
        ),
    )


@dataclass
class _RunPenalties:
    rules: GameRules | None
    # Each entry retains its calibration for as long as the identity is used as a key.
    entries: OrderedDict[tuple[int, Context, str | None, str], tuple[Calibration, Factor]] = field(
        default_factory=OrderedDict
    )


_RUN_PENALTIES: ContextVar[_RunPenalties | None] = ContextVar("run_penalties", default=None)
_MAX_PENALTY_FACTORS = 1024


@contextmanager
def reuse_ranking_penalties(rules: GameRules) -> Iterator[None]:
    """Reuse factors only while evaluating the same dated ranking and its calibrations."""
    cache = _RunPenalties(rules)
    token = _RUN_PENALTIES.set(cache)
    try:
        yield
    finally:
        cache.rules = None
        cache.entries.clear()
        _RUN_PENALTIES.reset(token)


def penalty_factor(context: Context, calibration: Calibration, rules: GameRules, base: str | None = None) -> Factor:
    cache = _RUN_PENALTIES.get()
    if cache is None or cache.rules is not rules or not prose.is_structured():
        return _penalty_factor(context, calibration, rules, base)
    key = (id(calibration), context, base, terms.current())
    found = cache.entries.get(key)
    if found is not None:
        cache.entries.move_to_end(key)
        return found[1]
    factor = _penalty_factor(context, calibration, rules, base)
    if len(cache.entries) >= _MAX_PENALTY_FACTORS:
        cache.entries.popitem(last=False)
    cache.entries[key] = calibration, factor
    return factor


def _penalty_factor(context: Context, calibration: Calibration, rules: GameRules, base: str | None = None) -> Factor:
    """Multiplicateur du paiement de ce système : mesuré ici, sondé par tes dons, appris par niveau, indicatif,
    ou inconnu. La vulnérabilité de la puissance visée n'en fait pas partie : elle se compte à part.

    Ordre de préférence : le rendement mesuré sur tes ventes **de ce système** (il porte tout ce que le
    jeu y applique, pénalités affichées comprises), puis celui qu'annoncent tes dons ici, puis la médiane
    apprise pour ce couple (SSP, BFP) sur tes ventes et tes dons, puis le multiplicateur indicatif des règles,
    toujours rapporté au niveau `base` de la loi utilisée (`coefficient_base`), sur un seul axe quand l'autre n'est
    pas connu, puis rien.
    Hors des effets où elles pèsent (la déstabilisation), `penalties_out_of_scope` : ni relevé, ni estimation, ni mesure
    de déstabilisation d'un système qui a changé de main.
    """
    if not rules.penalties_apply(context.activity):
        return penalties_out_of_scope(context, calibration, rules, base)
    level = _penalty_level(context, calibration, rules, base)
    if context.system_stale:
        # là où le rendement du système s'explique : ce qui n'y entre plus, et pourquoi (la SSP suit l'état)
        return replace(
            level,
            detail=prose.text(
                N_("{0} ; {1}"), prose.native(level.detail), prose.native(stale_sales_text(context.system_stale))
            ),
        )
    return level


def stale_sales_text(count: int) -> str:
    """« 13 vente(s) faite(s) dans un état quitté, non comptée(s) » : tes ventes appariées d'un système faites dans un
    état Powerplay qu'il a quitté depuis (`Calibration.stale_samples`) ne disent plus son rendement."""
    return prose.plural_text(
        Nn_(
            "{0} vente(s) faite(s) dans un état quitté, non comptée(s)",
            "{0} vente(s) faite(s) dans un état quitté, non comptée(s)",
        ),
        prose.count_ref(0),
        prose.native(count, ""),
    )


def _penalty_level(context: Context, calibration: Calibration, rules: GameRules, base: str | None = None) -> Factor:
    """L'échelle de préférence de `penalty_factor`, sans la condition d'effet.

    Une pénalité inconnue n'est pas « aucune pénalité » : quand un seul des deux axes est connu (BFP déduite de la
    distance au front, SSP inconnue faute d'état Powerplay), il se compte au multiplicateur indicatif, en confiance C,
    et l'autre se dit. Le 30/09/2026, 2 705 systèmes sans état connu étaient comptés sans pénalité, dont environ 1 900
    en BFP estimée Very High : ils passaient devant tout au tri par rendement. Quand aucun des deux n'est connu, le
    score prend le niveau supposé par le fichier de règles (`[score.penalties] unknown`, Standard / Very High : celui
    où la loi était livrée avant de l'être au niveau sans pénalité, donc ce que ces systèmes valaient déjà)."""
    base = base or coefficient_base(calibration, rules)
    estimate = (
        prose.plural_text(
            Nn_(
                " ; niveau déduit de tes {0} relevé(s), pas lu ici", " ; niveau déduit de tes {0} relevé(s), pas lu ici"
            ),
            prose.count_ref(0),
            prose.native(context.readings, ""),
        )
        if context.estimated
        else ""
    )
    if context.system_ratio is not None and context.system_samples:
        sales = prose.plural_text(
            Nn_("{0} vente(s) appariée(s) ici", "{0} vente(s) appariée(s) ici"),
            prose.count_ref(0),
            prose.native(context.system_samples, ""),
        )
        return Factor(
            context.system_ratio,
            "toi",
            prose.text(N_("rendement mesuré dans ce système : {0}"), prose.native(sales, "")),
        )
    if context.donation_ratio is not None and context.donation_samples:
        rate = (
            prose.legacy_decimal_replace(
                prose.plural_text(
                    Nn_(", {0} mérites par million", ", {0} mérites par million"),
                    prose.count_ref(0),
                    prose.native(context.donation_rate, ".1f"),
                ),
                ".",
                ",",
            )
            if context.donation_rate
            else ""
        )
        scale = calibration.donation_scale_samples
        return Factor(
            context.donation_ratio,
            "toi",
            prose.counted_text(
                (
                    lambda _args: (
                        Ctx(
                            "ranking.e3-233.count.pp",
                            (
                                "sondé par tes dons ici : {0} don(s) payé(s){1}, échelle calée sur {2} système(s) à "
                                "la fois minés et sondés"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-233.count.sp",
                            (
                                "sondé par tes dons ici : {0} don(s) payé(s){1}, échelle calée sur {2} système(s) à "
                                "la fois minés et sondés"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-233.count.ps",
                            (
                                "sondé par tes dons ici : {0} don(s) payé(s){1}, échelle calée sur {2} système(s) à "
                                "la fois minés et sondés"
                            ),
                            *_args,
                        ),
                        Ctx(
                            "ranking.e3-233.count.ss",
                            (
                                "sondé par tes dons ici : {0} don(s) payé(s){1}, échelle calée sur {2} système(s) à "
                                "la fois minés et sondés"
                            ),
                            *_args,
                        ),
                    )
                )((prose.native(context.donation_samples, ""), prose.native(rate, ""), prose.native(scale, ""))),
                (prose.count_ref(0), prose.count_ref(2)),
            ),
        )
    if not context.ssp and not context.bfp:
        # rien de connu : le niveau supposé par le fichier de règles (`[score.penalties] unknown`), pas « aucune
        # pénalité » ; sans lui, ou s'il manque à la table, le score compte sans et le dit
        assumed = rules.score.penalties_unknown
        if assumed:
            base_ssp, base_bfp = base.split(":")
            guess_ssp, guess_bfp = assumed.split(":")
            ssp = _relative(rules.score.penalties.get("ssp", {}), guess_ssp, base_ssp)
            bfp = _relative(rules.score.penalties.get("bfp", {}), guess_bfp, base_bfp)
            if ssp is not None and bfp is not None:
                level = prose.text(
                    N_("SSP {0} / BFP {1}"),
                    prose.native(prose.term("penalty_level", guess_ssp), ""),
                    prose.native(prose.term("penalty_level", guess_bfp), ""),
                )
                return Factor(
                    round(ssp * bfp, 3),
                    "règles",
                    prose.text(
                        N_("{0} : comptées au niveau supposé {1} (fichier de règles)"),
                        prose.native(prose.text(UNREAD_PENALTIES), ""),
                        prose.native(level, ""),
                    ),
                    unread_penalties=True,
                )
        return Factor(
            None,
            None,
            prose.text(N_("{0} : non comptées"), prose.native(prose.text(UNREAD_PENALTIES), "")),
            unread_penalties=True,
        )
    labels = prose.join(
        " / ",
        (
            prose.text(N_("{0} {1}"), prose.native(name, ""), prose.native(prose.term("penalty_level", level), ""))
            for name, level in (("SSP", context.ssp), ("BFP", context.bfp))
            if level
        ),
    )
    key = context.penalty_key
    if key is not None:
        learned = calibration.penalties.get(key)
        samples = calibration.penalty_samples.get(key, 0)
        if learned is not None and samples >= rules.score.min_samples and not context.estimated:
            return Factor(
                learned,
                "toi",
                prose.plural_text(
                    Nn_(
                        "{0} mesure(s) en {1} (ventes appariées, dons)", "{0} mesure(s) en {1} (ventes appariées, dons)"
                    ),
                    prose.count_ref(0),
                    prose.native(samples, ""),
                    prose.native(labels, ""),
                ),
            )
        if learned is not None and samples >= rules.score.min_samples:
            return Factor(
                learned,
                "règles",
                prose.plural_text(
                    Nn_(
                        "{0} mesure(s) en {1} (ventes appariées, dons){2}",
                        "{0} mesure(s) en {1} (ventes appariées, dons){2}",
                    ),
                    prose.count_ref(0),
                    prose.native(samples, ""),
                    prose.native(labels, ""),
                    prose.native(estimate, ""),
                ),
            )
        if key == base:
            source = "toi" if calibration.merits_coefficient and not context.estimated else "règles"
            same = (
                prose.text(N_("{0} : aucune pénalité"), prose.native(labels, ""))
                if base == STANDARD_KEY
                else prose.text(N_("{0} : niveau de la loi, déjà compris dans la formule"), prose.native(labels, ""))
            )
            return Factor(1.0, source, prose.add(same, estimate))
        if learned is not None:
            # sous le seuil de la confiance B, une mesure vaut encore mieux que la table : elle compte, en confiance C
            return Factor(
                learned,
                "règles",
                prose.plural_text(
                    Nn_(
                        "{0} : mesuré sur {1} vente(s) ou don(s), {2} requis pour la confiance B{3}",
                        "{0} : mesuré sur {1} vente(s) ou don(s), {2} requis pour la confiance B{3}",
                    ),
                    prose.count_ref(1),
                    prose.native(labels, ""),
                    prose.native(samples, ""),
                    prose.native(rules.score.min_samples, ""),
                    prose.native(estimate, ""),
                ),
            )
    tables = rules.score.penalties
    base_ssp, base_bfp = base.split(":")
    ssp = _relative(tables.get("ssp", {}), context.ssp, base_ssp) if context.ssp else None
    bfp = _relative(tables.get("bfp", {}), context.bfp, base_bfp) if context.bfp else None
    reference = ""
    if base != STANDARD_KEY:
        reference = prose.text(
            N_(", par rapport au niveau de la loi (SSP {0} / BFP {1})"),
            prose.native(prose.term("penalty_level", base_ssp), ""),
            prose.native(prose.term("penalty_level", base_bfp), ""),
        )
    source = rules.score.penalties_source or "règles"
    if ssp is None or bfp is None:
        # les deux axes se multiplient : celui que la table connaît se compte, l'autre se dit — non relevé, ou relevé
        # à un niveau que la table ignore, avec alors le sens dans lequel il ferait bouger le score
        axes = (("SSP", context.ssp, ssp), ("BFP", context.bfp, bfp))
        unread = [name for name, level, _value in axes if not level]
        untabled = [name for name, level, value in axes if level and value is None]
        gaps = [prose.text(N_("{0} non relevée"), prose.native(name, "")) for name in unread]
        if untabled:
            gaps.append(
                prose.text(
                    N_("marche {0} sans multiplicateur indicatif"),
                    prose.native(prose.join(prose.text(N_(" et ")), untabled), ""),
                )
            )
        side = "" if unread else _lighter_than(context, base_ssp, base_bfp)
        tail = prose.text(
            N_(" : {0}{1}, non comptée{2}{3}"),
            prose.native(prose.join(", ", gaps), ""),
            prose.native(reference, ""),
            prose.native(side, ""),
            prose.native(estimate, ""),
        )
        known = ssp if bfp is None else bfp
        if known is None or known == 1.0:
            # l'axe connu ne dit rien (même niveau que la loi) : rien à compter, seul l'autre aurait bougé le score
            return Factor(None, None, prose.add(labels, tail))
        kept = "SSP" if bfp is None else "BFP"
        return Factor(
            round(known, 3),
            "règles",
            prose.text(
                N_("{0}, indicatif ({1}) sur le seul {2}{3}"),
                prose.native(labels, ""),
                prose.native(source, ""),
                prose.native(kept, ""),
                prose.native(tail, ""),
            ),
        )
    return Factor(
        round(ssp * bfp, 3),
        "règles",
        prose.text(
            N_("{0}, indicatif ({1}){2}{3}"),
            prose.native(labels, ""),
            prose.native(source, ""),
            prose.native(reference, ""),
            prose.native(estimate, ""),
        ),
    )


def max_system_factor(
    calibration: Calibration, rules: GameRules, power: str | None = None, base: str | None = None
) -> dict[str, Any]:
    """Taux le plus haut qu'un système peut offrir à la vente de minerai, rapporté à la loi de base : la puissance la
    plus vulnérable au minage (Zemina Torval, ×1,5) en SSP et BFP Standard. La loi étant celle du niveau sans
    pénalité, ce taux vaut ×1,50 (×1,83 ciblé) ; il ne vaudrait autre chose qu'avec un fichier de règles dont la loi est
    donnée à un autre niveau (`merits_coefficient_penalties`). C'est le mieux connu par étiquette, pas une borne : HIP
    84404 paie 5/9 sous la même étiquette Standard / Very High que deux systèmes qui paient 1/2 (30/09/2026).
    `focused_value` y ajoute le bonus ciblé de ta puissance.
    Rend {value, focused_value, vulnerability, penalty, targets, label, estimated, detail}.
    """
    best = max((rules.vulnerability(target) for target in rules.vulnerabilities), default=1.0)
    targets = sorted(target for target in rules.vulnerabilities if best > 1.0 and rules.vulnerability(target) == best)
    context = Context(
        activity="undermining",
        ssp="standard",
        bfp="standard",
        vulnerability=best,
        target_power=", ".join(targets) or None,
    )
    penalty = penalty_factor(context, calibration, rules, base or coefficient_base(calibration, rules))
    value = best * (penalty.value if penalty.value is not None else 1.0)
    general = rules.bonus(power, "undermining")
    focused = (1.0 + general + rules.bonus(power, "focused_undermining")) / (1.0 + general)
    label = prose.term_text(
        N_("{0} en SSP et BFP Standard"),
        N_("{0} en SSP et BFP {1}"),
        prose.native(", ".join(targets) or prose.text(N_("puissance non vulnérable")), ""),
        bindings=(("penalty_level", "standard"),),
    )
    return {
        "value": round(value, 3),
        "focused_value": round(value * focused, 3),
        "vulnerability": best,
        "penalty": penalty.value,
        "targets": targets,
        "label": label,
        "estimated": penalty.source != "toi",
        "detail": prose.legacy_decimal_replace(
            prose.text(
                N_("{0} : vulnérabilité ×{1} × pénalités ×{2} ({3})"),
                prose.native(label, ""),
                prose.native(best, "g"),
                prose.native(penalty.value or 1.0, "g"),
                prose.native(penalty.detail, ""),
            ),
            ".",
            ",",
        ),
    }


def system_factor(
    context: Context, calibration: Calibration, rules: GameRules, base: str | None = None
) -> dict[str, Any]:
    """Taux du système pour la vente de minerai : vulnérabilité × pénalités, rapporté à la loi de base.

    La loi de base est celle d'une puissance non vulnérable au niveau sans pénalité (celui du fichier de règles quand
    sa loi est donnée à un autre niveau). Quand les pénalités restent inconnues, le taux ne compte que la vulnérabilité
    et se dit estimé. Rend
    {value, vulnerability, penalty, estimated, detail}.
    """
    penalty = penalty_factor(context, calibration, rules, base)
    value = context.vulnerability * (penalty.value if penalty.value is not None else 1.0)
    parts = [text for text in (vulnerability_text(context),) if text]
    if penalty.value is not None:
        parts.append(
            prose.add(
                prose.legacy_decimal_replace(
                    prose.text(N_("pénalités ×{0}"), prose.native(penalty.value, "g")), ".", ","
                ),
                prose.text(N_(" ({0})"), prose.native(penalty.detail, "")),
            )
        )
    else:
        parts.append(prose.text(N_("pénalités non comptées ({0})"), prose.native(penalty.detail, "")))
    return {
        "value": round(value, 3),
        "vulnerability": context.vulnerability,
        "penalty": penalty.value,
        "estimated": penalty.value is None or penalty.source != "toi",
        "detail": prose.join(prose.text(N_(" ; ")), parts),
    }


def _relative(table: dict[str, float], level: str | None, base: str) -> float | None:
    """Multiplicateur du niveau `level` rapporté à celui de la loi : 1.0 à niveau égal, None quand
    l'un des deux manque à la table indicative (rien d'inventé, le score le dit et compte sans)."""
    if level == base:
        return 1.0
    here, there = table.get(level or ""), table.get(base)
    if here is None or there is None or not there:
        return None
    return here / there


def _lighter_than(context: Context, base_ssp: str, base_bfp: str) -> str:
    """Précise si le système est moins pénalisé que le niveau de la loi : l'estimation est alors prudente."""

    def rank(level: str | None) -> int:
        return PENALTY_LEVELS.index(level) if level in PENALTY_LEVELS else -1

    if rank(context.ssp) <= rank(base_ssp) and rank(context.bfp) <= rank(base_bfp):
        return prose.text(N_(" (moins pénalisé que le niveau de la loi : estimation prudente)"))
    if rank(context.ssp) >= rank(base_ssp) and rank(context.bfp) >= rank(base_bfp):
        return prose.text(N_(" (plus pénalisé que le niveau de la loi : estimation optimiste)"))
    return ""


@dataclass(frozen=True)
class MeritScore:
    merits_per_hour: float | None
    confidence: str | None
    tons_per_hour: Factor
    merits_per_ton: Factor
    # mérites par heure passée à miner, trajet et vente exclus : ce que vaut le gisement lui-même,
    # sans le temps de boucle. Le score, lui, reste ce qu'une heure de jeu rapporte.
    merits_per_hour_mining: float | None = None
    price: int | None = None
    lot_tons: float | None = None
    activity: str | None = None
    bonus: float = 0.0
    penalty: Factor = field(default_factory=lambda: Factor(None))
    notes: tuple[str, ...] = ()
    # vulnérabilité de la puissance visée à la vente de minerai, comptée dans la valeur par tonne
    vulnerability: float = 1.0
    target_power: str | None = None
    # ce que tes boucles ont payé ici, pour mémoire (prix d'alors, panier réel et tonnes perdues compris)
    measured: dict[str, Any] | None = None
    # éthos de ta puissance pour la vente de minerai, compté dans la valeur par tonne
    ethos: float = 1.0
    # part du temps de boucle passée à miner que le score a comptée (None : non comptée) ; les options du système la
    # reprennent (`candidates._score_options`)
    loop_share: float | None = None
    # une boucle au Rhino : tes sorties en trois temps dont le débit au travail est celui du score (D217) ; la boucle
    # d'acquisition y ajoute l'installation et le retour à bord
    rhino: RhinoWork | None = None

    # Conditional whole-loop merits/hour, before the selected market's demand adjustment.
    ground_placement: dict[str, float | None] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "merits_per_hour": self.merits_per_hour,
            "merits_per_hour_mining": self.merits_per_hour_mining,
            "confidence": self.confidence,
            "tons_per_hour": self.tons_per_hour.as_dict(),
            "merits_per_ton": self.merits_per_ton.as_dict(),
            "price": self.price,
            "lot_tons": self.lot_tons,
            "activity": self.activity,
            "bonus": self.bonus,
            "vulnerability": self.vulnerability,
            "ethos": self.ethos,
            "target_power": self.target_power,
            "penalty": self.penalty.as_dict(),
            "notes": list(self.notes),
            "measured": self.measured,
            "rhino": self.rhino.as_dict() if self.rhino is not None else None,
            **({"ground_placement": self.ground_placement.copy()} if self.ground_placement is not None else {}),
        }


def score_candidate(
    price: int | None,
    method: str | None,
    summary: TrialSummary,
    calibration: Calibration,
    rules: GameRules,
    context: Context | None = None,
    basket: Factor | None = None,
    hotspot: bool | None = None,
    hotspot_share: float | None = None,
    fragments_bonus: float = 0.0,
    fragments_label: str = "",
    commodity: str | None = None,
    ring_class: str | None = None,
    presence: float | None = None,
    site_fragments: float = 0.0,
    loop: Factor | None = None,
    site_name: str | None = None,
    capacity: int | None = None,
    trip: Factor | None = None,
    ground_seen: bool | None = None,
    role_context: ship_roles.RoleEvaluationContext | None = None,
    method_established: bool = True,
    local_rate_established: bool | None = None,
    loop_established: bool | None = None,
    basket_established: bool | None = None,
    *,
    ground_rigs: int | None = None,
    ground_placement_unmeasured: bool = False,
    placement_rates: bool = True,
    ground_reference: TrialSummary | None = None,
    valuation_receipt: list[str] | None = None,
    loop_note_receipt: list[int | None] | None = None,
    old_quote: bool | None = None,
    describe_cycle: bool = True,
) -> MeritScore:
    """Mérites par heure théoriques pour vendre `price` cr/t de minerai extrait avec `method` dans ce contexte.

    `basket` : mérites par tonne du panier réellement extrait sur ce site (composition de tes sessions, chaque
    marchandise à son meilleur acheteur, l'invendable à zéro) ; il remplace le prix de la seule marchandise retenue.
    `hotspot` : la marchandise visée est-elle en hotspot sur l'anneau du site ? Sans débit mesuré ici, le débit
    vient de tes sessions dans le même contexte ; sans session hors hotspot, un site sans hotspot est compté à
    `plain_rate_share` du débit mesuré en hotspot (fichier de règles, confiance C). `commodity` et `ring_class` : la
    marchandise visée et la classe de son anneau, dont un hotspot prend le débit propre (`_commodity_hotspot_rate`).
    `presence` : hors hotspot, la part des astéroïdes qui portent la marchandise visée (l'a priori qui classe déjà les
    options) ; le débit hors hotspot de référence s'y ramène quand elle est plus rare que ce qui le fonde
    (`_plain_presence`).
    `site_fragments` : l'avantage d'escadron sur les fragments que portaient en moyenne tes sessions du site
    (`candidates.site_fragments`) : retiré du débit mesuré là, comme le calibrage le retire de chaque session, avant
    que `fragments_bonus` rende celui qui vaut aujourd'hui. `loop` : la part du temps de boucle passée à miner quand
    l'évaluation la chiffre elle-même (l'acquisition, minerai d'un appui vendu dans la cible), au lieu de la médiane de
    tes boucles mesurées ; `site_name` : le système du site quand ce n'est pas celui évalué.
    Au sol (D217), avec une soute de minage (`capacity`) ou une boucle chiffrée : le débit est celui de tes sorties du
    Rhino au travail (tes foreuses à la dernière sortie × le débit d'une foreuse, `trials.RhinoWork`), et la boucle
    compte la soute à ce débit, l'installation et le retour à bord d'une sortie, puis `trip` (le trajet jusqu'à la
    vente, la vente et le retour au corps, mesurés sur tes boucles) : `rhino_share`. `ground_seen` : la marchandise
    est-elle vue sur ce corps (raffinée par tes sorties du Rhino, notée dans un de ses emplacements) ? Faux, elle n'y
    est que supposée (le type du corps l'admet, `[mining.planetary]`) : le débit au travail se compte au plus bas, à
    une foreuse, et la confiance est C (D224) ; None hors du sol.
    En acquisition, la valeur suit la loi mesurée de l'effet (`ScoreRules.effect_law`, source « loi ») : sans pénalité
    ni bonus d'effet, elle laisse la confiance à B quand le débit est mesuré.

    The optional evidence guards keep the existing default behavior for callers
    whose inputs are established. A missing method suppresses the current rate;
    an unqualified local rate, basket or loop is not substituted for that method.
    Historical measurements and the independent system penalty remain available.
    ground_reference supplies only per-rig throughput and setup/return timing
    from the same system when the body's own sorties cannot establish them.
    placement_rates=False skips the two endpoints during selection.
    describe_cycle=False skips transient descriptions while comparing sale rates.
    """
    context = context or Context()
    score_rules = rules.score
    notes: list[str] = []
    basket_ratio, basket_samples = calibration.basket_reference(method)
    loop_share, loop_samples = calibration.loop_reference(method)
    ordinary_evidence = method not in SEPARATE_ASTEROID_METHODS
    if local_rate_established is None:
        local_rate_established = ordinary_evidence
    if loop_established is None:
        loop_established = ordinary_evidence
    if basket_established is None:
        basket_established = ordinary_evidence
    laser_history = calibration.loops.mining.extraction_history if method == "laser" else None
    historical_sales_match = True
    if laser_history is not None:
        if summary.session_ids and not laser_history.laser.session_ids.issuperset(summary.session_ids):
            local_rate_established = False
            basket = None
        historical_sales_match = laser_history.laser.timed_sale_ids.issuperset(summary.sale_ids or ())
    if loop_note_receipt is not None:
        loop_note_receipt.append(None)
        describe_cycle = True  # The caller will display the note referenced by the receipt.
    # Historical cycles reflect the prices, commodity mix and discarded cargo of those runs. Score all systems at
    # current prices using their available local measurements of output, payout and mix.
    measured = None
    if summary.merits_per_hour is not None:
        measured = {
            "merits_per_hour": summary.merits_per_hour,
            "merits_per_hour_mining": summary.merits_per_hour_mining,
            "merits_per_ton": summary.merits_per_ton,
            "loops": summary.loops,
            "paired_sales": summary.paired_sales,
            "lost_tons": summary.quay_tons + summary.backlog_tons + summary.carrier_tons,
            "quay_tons": summary.quay_tons,
            "backlog_tons": summary.backlog_tons,
            "carrier_tons": summary.carrier_tons,
            "sold_tons": summary.sold_tons,
        }
        if not local_rate_established or not method_established or not historical_sales_match:
            measured["current_rate_attributed"] = False
    family = FAMILY_OF_METHOD.get(method or "", "asteroid")
    long_enough = summary.mining_seconds >= score_rules.min_session_seconds
    # au sol, le débit au travail de tes sorties du Rhino, quand la boucle se chiffre (D217)
    work: RhinoWork | None = None
    work_where = ""
    counted = bool(capacity) or loop is not None
    supposed = family == "planetary" and ground_seen is False
    if local_rate_established and summary.tons_per_hour is not None and not long_enough:
        notes.append(
            prose.plural_text(
                Nn_(
                    (
                        "{0} session(s) ici trop courte(s) ({1} min, minimum {2} min) : débit mesuré ici non "
                        "retenu, extrapolation trompeuse"
                    ),
                    (
                        "{0} session(s) ici trop courte(s) ({1} min, minimum {2} min) : débit mesuré ici non "
                        "retenu, extrapolation trompeuse"
                    ),
                ),
                prose.count_ref(0),
                prose.native(summary.sessions, ""),
                prose.native(summary.mining_seconds // 60, ""),
                prose.native(score_rules.min_session_seconds // 60, ""),
            )
        )
    context_rate = (
        _context_rate(
            family,
            hotspot,
            calibration,
            rules,
            share=hotspot_share,
            commodity=commodity,
            ring_class=ring_class,
            presence=presence,
        )
        if method_established
        else None
    )
    if not method_established:
        rate = Factor(None)
    elif (
        local_rate_established
        and summary.tons_per_hour is not None
        and long_enough
        and (role_context is None or role_context.role.legacy or family == "planetary")
    ):
        where = prose.text(N_("à {0}"), prose.native(site_name, "")) if site_name else prose.text(N_("ici"))
        measured_where = "appui" if site_name else "site"  # mesuré là où l'on mine, pas ici (l'appui d'une acquisition)
        sessions = prose.plural_text(
            Nn_("{0} session(s) {1}", "{0} session(s) {1}"),
            prose.count_ref(0),
            prose.native(summary.sessions, ""),
            prose.native(where, ""),
        )
        if family == "planetary":
            # tes sorties du Rhino : de la sortie au retour à bord, foreuses lues au rythme des récoltes
            # (`[mining.rhino]`)
            rigs = getattr(summary, "rigs", None)
            sessions = prose.add(
                prose.plural_text(
                    Nn_("{0} sortie(s) du Rhino {1}", "{0} sortie(s) du Rhino {1}"),
                    prose.count_ref(0),
                    prose.native(summary.sessions, ""),
                    prose.native(where, ""),
                ),
                prose.plural_text(
                    Nn_(", ≈ {0} foreuse(s) au rythme de tes récoltes", ", ≈ {0} foreuse(s) au rythme de tes récoltes"),
                    prose.count_ref(0),
                    prose.native(rigs, ""),
                )
                if rigs
                else "",
            )
        rate = Factor(summary.tons_per_hour, measured_where, sessions)
        if family == "planetary" and counted and summary.rhino is not None:
            work, work_where = summary.rhino, where
            rate = Factor(work.rate, measured_where, rhino_rate_text(work, where) if describe_cycle else "")
        if site_fragments > 0 and family in FRAGMENT_FAMILIES:
            # ces sessions portaient l'avantage sur les fragments : retiré, il est rendu plus bas là où il vaut
            rate = Factor(
                round(float(summary.tons_per_hour) / (1.0 + site_fragments), 1),
                measured_where,
                prose.text(
                    N_("{0} ; avantage d'escadron sur les fragments qu'elles portaient retiré ({1} en moyenne)"),
                    prose.native(rate.detail, ""),
                    prose.native(site_fragments, "+.0%"),
                ),
            )
    elif context_rate is not None:
        rate = context_rate
    elif family in calibration.tons_per_hour and (
        calibration.session_samples.get(family, 0) >= score_rules.min_samples
        or family == "asteroid"
        and calibration.mining_rate_basis in {"sparse_same_tools", "sparse_tool_family"}
    ):
        rate = Factor(
            calibration.tons_per_hour[family],
            "toi",
            prose.add(
                prose.plural_text(
                    Nn_("médiane de {0} session(s) {1} ailleurs", "médiane de {0} session(s) {1} ailleurs"),
                    prose.count_ref(0),
                    prose.native(calibration.session_samples[family], ""),
                    prose.native(prose.text(FAMILY_LABELS[family]), ""),
                ),
                _equipment(calibration, rules, calibration.ship) if family == "asteroid" and describe_cycle else "",
            ),
        )
        if family == "planetary" and counted and calibration.rhino is not None:
            work, work_where = calibration.rhino, "ailleurs"
            rate = Factor(work.rate, "toi", rhino_rate_text(work, "ailleurs") if describe_cycle else "")
    elif family in score_rules.tons_per_hour:
        rate = Factor(
            score_rules.tons_per_hour[family], "règles", prose.text(N_("débit par défaut du fichier de règles"))
        )
    else:
        rate = Factor(
            None,
            None,
            prose.text(
                N_("aucune session {0} mesurée, pas de débit par défaut"),
                prose.native(prose.text(FAMILY_LABELS[family]), ""),
            ),
        )
    positioned = (
        family == "planetary"
        and ground_seen is True
        and type(ground_rigs) is int
        and 0 < ground_rigs <= rules.rhino.max_rigs
    )
    rank_rigs = None
    if supposed:
        rank_rigs = rules.rhino.placement_low_rigs
    elif family == "planetary" and not positioned and (ground_seen is True or ground_placement_unmeasured):
        rank_rigs = rules.rhino.placement_rank_rigs
    placement = None
    if rank_rigs is not None and placement_rates:
        placement = {
            "low_rigs": rules.rhino.placement_low_rigs,
            "rank_rigs": rank_rigs,
            "high_rigs": rules.rhino.placement_high_rigs,
            "low_rate": None,
            "high_rate": None,
        }
        if supposed:
            placement["conditional"] = True
    per_rig = work.per_rig if work is not None else None
    if work is None and rate.source in ("site", "appui"):
        per_rig = summary.sortie_rate_per_rig
    borrowed_rig_rate = False
    if (
        method_established
        and (positioned or rank_rigs is not None)
        and not (rate.source in ("site", "appui") and per_rig)
    ):
        donor_work = calibration.rhino if counted else None
        donor_rate = calibration.rhino_sortie_per_rig
        donor_site = N_("sur d’autres sites")
        if (
            ground_reference is not None
            and ground_reference.mining_seconds >= score_rules.min_session_seconds
            and (counted and ground_reference.rhino or ground_reference.sortie_rate_per_rig)
        ):
            donor_work = ground_reference.rhino if counted else None
            donor_rate = ground_reference.sortie_rate_per_rig
            donor_site = N_("dans les relevés du système")
        if donor_work is not None or donor_rate:
            work = donor_work
            per_rig = work.per_rig if work is not None else donor_rate
            work_where = prose.text(donor_site)
            rate = Factor(per_rig, "toi", prose.text(N_("Sorties du Rhino {0}"), prose.native(work_where)))
            borrowed_rig_rate = True
    if positioned and work is not None:
        work = replace(work, rigs=ground_rigs)
        rate = Factor(
            work.rate, rate.source, rhino_rate_text(work, work_where, positioned=True) if describe_cycle else ""
        )
    elif positioned and per_rig:
        if borrowed_rig_rate:
            notes.append(rate.detail)
        rate = Factor(
            rounded_rig_rate(per_rig * ground_rigs),
            rate.source,
            prose.text(
                N_("{0} t/h par foreuse sur les sorties mesurées, {1} au meilleur emplacement observé pour ce minerai"),
                _rhino_rate_number(per_rig, ".1f"),
                prose.native(prose.rig_text(prose.native(ground_rigs), ground_rigs > 1), ""),
            ),
        )
    elif rank_rigs is not None and per_rig:
        if not describe_cycle:
            detail = ""
        elif work is not None:
            detail = rhino_rate_text(work, work_where, supposed=supposed, assumed_rigs=rank_rigs)
        else:
            detail = prose.text(
                N_("{0}. Débit par foreuse sur la sortie entière : {1} t/h. Placement estimé : {2}."),
                prose.native(rate.detail),
                prose.legacy_decimal_replace(_rhino_rate_number(per_rig, ".1f")),
                _ranked_rigs_text(rank_rigs),
            )
        rate = Factor(rounded_rig_rate(per_rig * rank_rigs), rate.source, detail)
    if supposed and (not per_rig or work is None):
        notes.append(
            prose.text(N_("minerai supposé sur ce corps (ni récolté ni noté par toi), d'après le type du corps"))
        )
    if fragments_bonus and family in FRAGMENT_FAMILIES and rate.value:
        # avantage d'escadron sur les fragments : chaque astéroïde en rend davantage, donc le débit monte,
        # que le débit vienne d'ici, de tes mesures ailleurs ou du fichier de règles. Il n'entre que s'il n'est
        # pas déjà dans la mesure qu'il multiplie (voir `candidates.squadron_effects`) ; le minage planétaire,
        # lui, n'extrait pas de fragments d'astéroïde.
        rate = Factor(
            round(float(rate.value) * (1.0 + fragments_bonus), 1),
            rate.source,
            prose.text(N_("{0} ; {1}"), prose.native(rate.detail, ""), prose.native(fragments_label, ""))
            if fragments_label
            else rate.detail,
            rate.note,
            rate.scale,
        )
    lot: float | None = None
    # Score penalties independently of prices: sale plans, ring advice and bounty estimates also use them.
    own = score_rules.effect_law(context.activity)
    if own is not None:
        # la loi mesurée de l'effet (l'acquisition) ne porte aucune pénalité : rien à ramener au niveau sans pénalité
        penalty = Factor(
            1.0,
            "loi",
            prose.term_text(
                N_("pénalités de déstabilisation : sans objet ici ({0}), loi mesurée de l'effet"),
                N_("pénalités de {1} : sans objet ici ({0}), loi mesurée de l'effet"),
                prose.native(effect_word(context.activity), ""),
                bindings=(("effect", "undermining"),),
            ),
        )
    else:
        penalty = penalty_factor(context, calibration, rules, coefficient_base(calibration, rules))
    if price is None:
        value = Factor(None, None, prose.text(N_("aucun prix utilisable")))
    else:
        if calibration.lot_tons is not None and calibration.lot_samples >= score_rules.min_samples:
            lot = calibration.lot_tons
            lot_text = prose.text(N_("lots de {0} t (médiane de tes ventes de minerai)"), prose.native(lot, "g"))
        else:
            lot = score_rules.sale_lot_tons
            lot_text = prose.text(N_("lots de {0} t (fichier de règles)"), prose.native(lot, "g")) if lot else ""
        if own is not None:
            coefficient: float | None = own
            source: str | None = "loi"
            detail = prose.add(
                law_text(score_rules, context.activity),
                prose.text(N_(", {0}"), prose.native(lot_text, "")) if lot_text else "",
            )
        elif calibration.merits_coefficient is not None and calibration.merits_samples >= score_rules.min_samples:
            coefficient = calibration.merits_coefficient
            source = "toi"
            detail = prose.text(
                N_("formule {0}, {1}"), prose.native(calibration.coefficient_note, ""), prose.native(lot_text, "")
            )
        elif score_rules.merits_coefficient is not None:
            coefficient = score_rules.merits_coefficient
            source = "règles"
            detail = prose.text(
                N_("loi du fichier de règles ({0}), {1}"),
                prose.native(score_rules.source or prose.text(N_("sans source")), ""),
                prose.native(lot_text, ""),
            )
        else:
            coefficient, source, detail = None, None, prose.text(N_("aucune formule de mérites dans les règles"))
        if coefficient is not None and lot:
            base = merits_per_ton(score_rules, coefficient, float(price), lot)
            bonus = 0.0 if own is not None else context.bonus  # la loi mesurée de l'effet porte déjà son bonus
            multiplier = (1.0 + bonus) * context.vulnerability * context.ethos * (1.0 + context.merit_bonus)
            if bonus:
                label = effect_word(context.activity)
                detail = prose.add(
                    detail,
                    prose.text(N_(", bonus {0} {1}"), prose.native(label, ""), prose.native(context.bonus, "+.0%")),
                )
            if context.vulnerability != 1.0:
                detail = prose.add(detail, prose.text(N_(", {0}"), prose.native(vulnerability_text(context), "")))
            if context.ethos != 1.0:
                detail = prose.add(detail, prose.text(N_(", {0}"), prose.native(ethos_text(context), "")))
            if context.merit_bonus:
                detail = prose.add(
                    detail,
                    prose.text(
                        N_(", {0}"),
                        prose.native(
                            context.merit_bonus_label
                            or prose.text(N_("avantage d’escadron +{0}"), prose.native(context.merit_bonus, ".0%")),
                            "",
                        ),
                    ),
                )
            if penalty.value is not None:
                multiplier *= penalty.value
            value = Factor(round(base * multiplier, 2), source, detail)
        elif coefficient is not None:
            value = Factor(None, None, prose.text(N_("taille de lot inconnue")))
        else:
            value = Factor(None, None, detail)
    valuation_branch = "single_price" if value.value is not None else "unavailable"
    if basket_established and basket is not None and basket.value is not None and value.value is not None:
        # le panier porte déjà le bonus, la vulnérabilité et l'avantage d'escadron (calculés par option) : seules
        # les pénalités du système lui manquent
        factor = penalty.value if penalty.value is not None else 1.0
        detail = prose.add(
            prose.add(
                basket.detail,
                prose.text(N_(" ; {0}"), prose.native(context.merit_bonus_label, ""))
                if context.merit_bonus_label
                else "",
            ),
            prose.text(N_(" ; composition des sessions supposée pour le site et la méthode retenus")),
        )
        value = Factor(round(float(basket.value) * factor, 2), basket.source or "site", detail)
        valuation_branch = "historical"
    elif (
        basket_established
        and basket is None
        and value.value is not None
        and basket_ratio is not None
        and basket_samples >= score_rules.min_samples
    ):
        value = Factor(
            round(value.value * basket_ratio, 2),
            value.source,
            prose.add(
                value.detail,
                prose.plural_text(
                    Nn_(
                        " ; ratio historique {0} (médiane de {1} système de vente), supposé ici",
                        " ; ratio historique {0} (médiane de {1} systèmes de vente), supposé ici",
                    ),
                    prose.count_ref(1),
                    prose.native(basket_ratio, ".0%"),
                    prose.native(basket_samples, ""),
                ),
            ),
        )
        valuation_branch = "ratio"
    elif value.value is not None and commodity:
        value = Factor(
            value.value,
            value.source,
            prose.add(
                value.detail,
                prose.text(N_(" ; tout le débit est supposé être du minerai visé : taux possiblement surestimé")),
            ),
        )
    if valuation_receipt is not None:
        valuation_receipt.append(valuation_branch)
    if rate.value is None or value.value is None:
        return MeritScore(
            None,
            None,
            rate,
            value,
            price=price,
            lot_tons=lot,
            activity=context.activity,
            bonus=context.bonus,
            penalty=penalty,
            notes=tuple(notes),
            vulnerability=context.vulnerability,
            target_power=context.target_power,
            measured=measured,
            ethos=context.ethos,
            ground_placement=placement,
        )
    penalty_unknown = penalty.value is None
    sources = {rate.source, value.source, penalty.source, loop.source if loop is not None else None}
    if rate.source == "site" and context.system_ratio is not None and context.system_samples:
        confidence = "A"  # débit et rendement du système mesurés ici : seul le prix est celui d'aujourd'hui
    else:
        confidence = "C" if "règles" in sources or penalty_unknown else "B"
    if commodity and valuation_branch == "single_price":
        confidence = "C"
    elif valuation_branch in {"historical", "ratio"} and confidence == "A":
        confidence = "B"
    if old_quote is not None and (basket.old_quote if valuation_branch == "historical" else old_quote):
        confidence = "C"
    if loop is not None and loop.source == "règles":
        confidence = "C"
    if supposed or borrowed_rig_rate:
        confidence = "C"
    if rank_rigs is not None and not supposed:
        confidence = "C"
        notes.append(
            prose.text(
                N_("Minerai vu sur ce corps. Le nombre de foreuses utilisables sur ce minerai reste à vérifier.")
            )
        )
    if penalty_unknown or penalty.unread_penalties:
        notes.append(penalty.detail)  # rien de relevé : dit en note, que le score compte sans ou au niveau supposé
    share: float | None = None
    if not loop_established:
        notes.append(prose.text(N_("temps de boucle pour cette méthode inconnu")))
    elif loop is not None and loop.value is not None:
        share = float(loop.value)
        if loop_note_receipt is not None:
            loop_note_receipt[-1] = len(notes)
        notes.append(loop.detail)
    elif work is not None and capacity:
        share, text = rhino_share(
            work, int(capacity), trip, rate=rate.value, precise=rank_rigs is not None, describe=describe_cycle
        )
        if loop_note_receipt is not None and trip is not None:
            loop_note_receipt[-1] = len(notes)
        notes.append(text)
    elif rank_rigs is not None and per_rig and capacity and trip is not None and trip.value is not None:
        # Whole-sortie throughput already includes setup and the return to the ship.
        share = _rhino_rotation_share(capacity / rate.value * 3600.0, trip.value)
        if loop_note_receipt is not None:
            loop_note_receipt[-1] = len(notes)
        notes.append(
            prose.text(
                N_("Sorties du Rhino et trajet de vente : {0} du temps en sortie, {1} de trajet."),
                prose.native(share, ".0%"),
                prose.native(_minutes(trip.value), ""),
            )
        )
    elif family != "planetary" and _physical_mining(role_context):
        local = calibration.local_trip
        hold = role_context.role.field(role_context.capacity_field()).value
        if local and hold and rate.value > 0:
            fill = hold / rate.value * 3600
            share = fill / (fill + local.seconds)
            if describe_cycle:
                models = ", ".join(calibration.loops.ship_name(model) for model in local.models) or "?"
                notes.append(
                    prose.text(
                        N_(
                            "Cycle local estimé pour {0} t à {1} t/h. Remplissage {2}, trajet avec vente et retour"
                            " {3}. Modèles de référence : {4}. Boucles : {5}. Retours mesurés : {6}."
                        ),
                        prose.native(hold, "g"),
                        prose.native(rate.value, "g"),
                        prose.native(_minutes(fill), ""),
                        prose.native(_minutes(local.seconds), ""),
                        prose.native(models, ""),
                        prose.native(local.samples, ""),
                        prose.native(local.measured_returns, ""),
                    )
                )
                if local.measured_returns < local.samples:
                    notes.append(prose.text(N_("Pour un retour sans mesure, le calcul reprend la durée de l’aller.")))
            if (
                local.basis != "model_tools"
                or local.samples < score_rules.min_samples
                or local.measured_returns < local.samples
            ):
                confidence = "C"
        else:
            confidence = "C"
            notes.append(prose.text(N_("Trajet local sans mesure. Le taux affiché couvre le temps de minage.")))
    elif loop_share and loop_samples:
        share = float(loop_share)
        notes.append(
            prose.plural_text(
                Nn_(
                    "boucle : {0} du temps en minage (médiane de {1} boucle(s) mesurée(s)), compté",
                    "boucle : {0} du temps en minage (médiane de {1} boucle(s) mesurée(s)), compté",
                ),
                prose.count_ref(1),
                prose.native(share, ".0%"),
                prose.native(loop_samples, ""),
            )
        )
    else:
        notes.append(prose.text(N_("temps de boucle non compté (aucune boucle mesurée)")))
    loop_value = share if share is not None else 1.0
    if describe_cycle:
        if rate.note:
            notes.append(rate.note)
        elif rate.source not in ("site", "appui") and basket is None:
            notes.append(
                prose.text(N_("débit de tes autres sessions, part de la marchandise sur ce site non prise en compte"))
            )
        if calibration.mining_rate_basis in {"sparse_same_tools", "sparse_tool_family"} and family == "asteroid":
            notes.append(prose.text(N_("Peu de sessions avec cet outillage. Le débit reste une estimation.")))
        elif (
            family == "asteroid"
            and rate.source == "toi"
            and calibration.tools
            and calibration.tools_samples < score_rules.min_samples
        ):
            notes.append(
                prose.plural_text(
                    Nn_(
                        (
                            "débit de sessions à outillages mêlés : {0} n'a pas encore {1} sessions comparables, "
                            "l'écart peut être grand"
                        ),
                        (
                            "débit de sessions à outillages mêlés : {0} n'a pas encore {1} sessions comparables, "
                            "l'écart peut être grand"
                        ),
                    ),
                    prose.count_ref(1),
                    prose.native(rules.tool_label(calibration.tools), ""),
                    prose.native(score_rules.min_samples, ""),
                )
            )
        conflict = rules.tool_conflict(calibration.tools)
        if conflict:
            notes.append(prose.text(N_("outillage : {0} (fichier de règles)"), prose.native(conflict, "")))
    if role_context is not None and not role_context.role.legacy:
        confidence = "C"
        notes.append(
            prose.text(
                N_(
                    "comparaison historique par famille ou outillage ; "
                    "cadence exacte de cette configuration non mesurée"
                )
            )
        )
        capacity_field = role_context.capacity_field()
        hold = role_context.role.field(capacity_field).value
        if capacity_field == "capacity":
            notes.append(prose.text(N_("Soute de minage automatique utilisée pour cette estimation.")))
        if hold is None or hold <= 0 or role_context.role.field("pad").value is None or role_context.role.reasons:
            return MeritScore(
                None,
                None,
                rate,
                value,
                price=price,
                lot_tons=lot,
                activity=context.activity,
                bonus=context.bonus,
                penalty=penalty,
                notes=tuple(notes),
                vulnerability=context.vulnerability,
                target_power=context.target_power,
                measured=measured,
                ethos=context.ethos,
                rhino=work,
                ground_placement=placement,
            )
    if placement is not None and per_rig and capacity and loop_established and share is not None:
        travel = loop.trip_seconds if loop is not None else (trip.value if trip is not None else None)
        if travel is not None:
            fixed = travel + (work.overhead_seconds if work is not None else 0.0)
            for bound, rigs in (
                ("low_rate", rules.rhino.placement_low_rigs),
                ("high_rate", rules.rhino.placement_high_rigs),
            ):
                throughput = rounded_rig_rate(per_rig * rigs)
                fraction = _rhino_rotation_share(capacity / throughput * 3600.0, fixed)
                placement[bound] = round(throughput * value.value * fraction, 1)
    return MeritScore(
        merits_per_hour=round(rate.value * value.value * loop_value, 1) if loop_established else None,
        merits_per_hour_mining=round(rate.value * value.value, 1),
        confidence=confidence if loop_established else None,
        tons_per_hour=rate,
        merits_per_ton=value,
        price=price,
        measured=measured,
        lot_tons=lot,
        activity=context.activity,
        bonus=context.bonus,
        penalty=penalty,
        notes=tuple(notes),
        vulnerability=context.vulnerability,
        target_power=context.target_power,
        ethos=context.ethos,
        loop_share=share,
        rhino=work,
        ground_placement=placement,
    )


def _minutes(seconds: float) -> str:
    """« 14 min », « 1,2 min » : une durée de boucle."""
    value = seconds / 60.0
    return (
        prose.text(N_("{0} min"), prose.native(value, ".0f"))
        if value >= 10
        else prose.legacy_decimal_replace(prose.text(N_("{0} min"), prose.native(value, ".1f")), ".", ",")
    )


def _rhino_rate_number(rate: float, spec: str) -> Any:
    """Display a measured sub-unit rate without turning it into zero."""
    return prose.native(rate, ".2g" if 0 < rate < 0.5 and float(format(rate, spec)) == 0 else spec)


def _ranked_rigs_text(rigs: float) -> Any:
    count = prose.native(rigs, "g")
    if rigs != int(rigs):
        count = prose.legacy_decimal_replace(count)
    return prose.rig_text(count, rigs > 1)


def rhino_rate_text(
    work: RhinoWork, where: str, *, supposed: bool = False, positioned: bool = False, assumed_rigs: float | None = None
) -> str:
    """Show measured Rhino output and the supporting observations."""
    rigs = (
        _ranked_rigs_text(assumed_rigs)
        if assumed_rigs is not None
        else prose.rig_text(prose.native(work.rigs), work.rigs > 1)
    )
    why = (
        prose.text(
            N_(
                "minerai supposé sur ce corps, ni récolté ni noté par toi : au plus bas, une foreuse "
                "; le débit d'une foreuse sur toutes tes sorties"
            )
        )
        if supposed
        else prose.text(
            N_("tes foreuses à la dernière sortie, lues au rythme de tes récoltes ; le débit d'une foreuse sur toutes")
        )
    )
    if assumed_rigs is not None and not supposed:
        why = prose.text(N_("placement à vérifier sur ce minerai ; hypothèse de tri et débit mesuré par foreuse"))
    elif positioned:
        why = prose.text(
            N_(
                "foreuses observées ensemble sur ce minerai au meilleur emplacement du corps, "
                "débit par foreuse mesuré sur les sorties"
            )
        )
    return prose.plural_text(
        Nn_(
            (
                "{0} sortie(s) du Rhino {1}, au travail : {2} × {3} t/h ({4}), {5} d'installation et "
                "{6} de retour à bord par sortie, comptés dans la boucle"
            ),
            (
                "{0} sortie(s) du Rhino {1}, au travail : {2} × {3} t/h ({4}), {5} d'installation et "
                "{6} de retour à bord par sortie, comptés dans la boucle"
            ),
        ),
        prose.count_ref(0),
        prose.native(work.sorties, ""),
        prose.native(where, ""),
        prose.native(rigs, ""),
        _rhino_rate_number(work.per_rig, ".0f"),
        prose.native(why, ""),
        prose.native(_minutes(work.setup_seconds), ""),
        prose.native(_minutes(work.end_seconds), ""),
    )


def _rhino_rotation_share(fill: float, fixed_seconds: float) -> float:
    return fill / (fill + fixed_seconds) if fill + fixed_seconds > 0 else 1.0


def rhino_share(
    work: RhinoWork,
    capacity: int,
    trip: Factor | None,
    *,
    rate: float | None = None,
    precise: bool = False,
    describe: bool = True,
) -> tuple[float, str]:
    """Estimate the fraction of a Rhino loop spent extracting. Fill the hold at the working rate, then allow once
    for deployment, reboarding and any measured sale trip. Larger holds spread fixed trip costs across more
    tonnes.
    """
    rate = work.rate if rate is None else rate
    fill = float(capacity) / rate * 3600.0 if rate > 0 else 0.0
    trip_s = float(trip.value) if trip is not None and trip.value else 0.0
    share = _rhino_rotation_share(fill, work.overhead_seconds + trip_s)
    result = share if precise else round(share, 3)
    if not describe:
        return result, ""
    text = prose.text(
        N_(
            "boucle au Rhino : {0} du temps au travail, {1} d'installation, {2} pour ta soute de "
            "{3} t à {4} t/h, {5} pour rentrer à bord"
        ),
        prose.native(share, ".0%"),
        prose.native(_minutes(work.setup_seconds), ""),
        prose.native(_minutes(fill), ""),
        prose.native(capacity, ""),
        _rhino_rate_number(rate, ".0f"),
        prose.native(_minutes(work.end_seconds), ""),
    )
    if trip is not None and trip.value is not None:
        text = prose.add(
            text,
            prose.text(N_(", {0} {1}"), prose.native(_minutes(trip_s), ""), prose.native(trip.detail, ""))
            if trip.detail
            else prose.text(N_(", {0} de trajet"), prose.native(_minutes(trip_s), "")),
        )
    else:
        text = prose.add(text, prose.text(N_(" ; trajet jusqu'à la vente non mesuré, non compté")))
    return result, prose.add(text, prose.text(N_(", compté")))


def _equipment(calibration: Calibration, rules: GameRules, ship: str | None) -> str:
    """Ce à quoi la médiane se restreint : ton outillage de coupe, ton vaisseau, ou rien."""
    if ship is None:
        return prose.text(N_(", tous équipements"))
    if calibration.tools:
        return prose.text(N_(" avec {0}"), prose.native(rules.tool_label(calibration.tools), ""))
    return prose.text(N_(" avec {0}"), prose.native(ship, ""))


def _body_signals(conn: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    """Hotspots du corps d'un anneau quand l'anneau n'a pas de relevé à lui (Spansh relève par corps)."""
    name = str(row["body_name"] or "")
    if not name.endswith(" Ring") or row["system_address"] is None:
        return None
    body = name[: -len(" Ring")].rsplit(" ", 1)[0]
    found = conn.execute(
        "SELECT signals FROM ring_signals WHERE system_address = ? AND body_name = ?", (row["system_address"], body)
    ).fetchone()
    return found[0] if found else None


def _context_rate(
    family: str,
    hotspot: bool | None,
    calibration: Calibration,
    rules: GameRules,
    share: float | None = None,
    commodity: str | None = None,
    ring_class: str | None = None,
    presence: float | None = None,
) -> Factor | None:
    """Débit de tes sessions dans le contexte du site (hotspot de la marchandise visée ou non), ou None.

    Sans session dans le contexte demandé : un site sans hotspot prend une part (`plain_rate_share`, règles)
    du débit mesuré en hotspot ; un site à hotspot prend le débit mesuré hors hotspot, sûrement prudent. Un hotspot
    de `commodity` (sur un anneau de classe `ring_class`) prend d'abord le débit de cette marchandise
    (`_commodity_hotspot_rate`). Hors hotspot, le débit se ramène à `presence`, la part des astéroïdes qui portent la
    marchandise visée, quand elle est plus rare que ce qui le fonde (`_plain_presence`).
    """
    if family != "asteroid" or hotspot is None:
        return None
    if hotspot and share is not None and share < 1.0:
        # A body-level hotspot can belong to another ring. Weight hotspot throughput against the commodity's
        # plain-ring presence when the surveyed ring is unknown.
        spot = _context_rate(family, True, calibration, rules, commodity=commodity, ring_class=ring_class)
        outside = rules.frequency_of(commodity, ring_class) if commodity else None
        plain = _context_rate(family, False, calibration, rules, presence=outside)
        if spot is not None and spot.value and plain is not None and plain.value:
            mixed = prose.add(float(share) * float(spot.value), (1.0 - float(share)) * float(plain.value))
            return Factor(
                round(mixed, 1),
                spot.source if plain.scale is None else "règles",
                prose.text(
                    N_(
                        "hotspot relevé sur le corps, pas par anneau : {0} de chances qu'il soit sur l'anneau "
                        "visé (mesuré sur les relevés par anneau), soit {1} t/h en hotspot et {2} t/h sinon"
                    ),
                    prose.native(float(share), ".0%"),
                    prose.native(float(spot.value), ".0f"),
                    prose.native(float(plain.value), ".0f"),
                ),
                note=spot.note or plain.note,
            )
    score_rules = rules.score
    minimum = score_rules.min_samples
    spot_ok = calibration.hotspot_rate is not None and calibration.hotspot_rate_samples >= minimum
    plain_ok = calibration.plain_rate is not None and calibration.plain_rate_samples >= minimum

    def where(ship: str | None) -> str:
        return _equipment(calibration, rules, ship)

    if hotspot and spot_ok:
        own = _commodity_hotspot_rate(calibration, rules, commodity, ring_class)
        if own is not None:
            return own
        return Factor(
            calibration.hotspot_rate,
            "toi",
            prose.plural_text(
                Nn_("médiane de {0} session(s) en hotspot{1}", "médiane de {0} session(s) en hotspot{1}"),
                prose.count_ref(0),
                prose.native(calibration.hotspot_rate_samples, ""),
                prose.native(where(calibration.hotspot_rate_ship), ""),
            ),
        )
    if not hotspot and plain_ok and calibration.plain_share is not None:
        return _plain_presence(
            Factor(
                calibration.plain_rate,
                "toi",
                prose.counted_text(
                    (
                        lambda _args: (
                            Ctx(
                                "ranking.e3-299.count.pp",
                                (
                                    "{0} de ton débit en hotspot, part mesurée sur un même vaisseau ({1} "
                                    "vaisseau(x), {2} "
                                    "session(s) hors hotspot)"
                                ),
                                *_args,
                            ),
                            Ctx(
                                "ranking.e3-299.count.sp",
                                (
                                    "{0} de ton débit en hotspot, part mesurée sur un même vaisseau ({1} "
                                    "vaisseau(x), {2} "
                                    "session(s) hors hotspot)"
                                ),
                                *_args,
                            ),
                            Ctx(
                                "ranking.e3-299.count.ps",
                                (
                                    "{0} de ton débit en hotspot, part mesurée sur un même vaisseau ({1} "
                                    "vaisseau(x), {2} "
                                    "session(s) hors hotspot)"
                                ),
                                *_args,
                            ),
                            Ctx(
                                "ranking.e3-299.count.ss",
                                (
                                    "{0} de ton débit en hotspot, part mesurée sur un même vaisseau ({1} "
                                    "vaisseau(x), {2} "
                                    "session(s) hors hotspot)"
                                ),
                                *_args,
                            ),
                        )
                    )(
                        (
                            prose.native(calibration.plain_share, ".0%"),
                            prose.native(calibration.plain_share_ships, ""),
                            prose.native(calibration.plain_rate_samples, ""),
                        )
                    ),
                    (prose.count_ref(1), prose.count_ref(2)),
                ),
            ),
            calibration,
            presence,
        )
    if not hotspot and plain_ok:
        return _plain_presence(
            Factor(
                calibration.plain_rate,
                "toi",
                prose.plural_text(
                    Nn_("médiane de {0} session(s) hors hotspot{1}", "médiane de {0} session(s) hors hotspot{1}"),
                    prose.count_ref(0),
                    prose.native(calibration.plain_rate_samples, ""),
                    prose.native(where(calibration.plain_rate_ship), ""),
                ),
            ),
            calibration,
            presence,
        )
    if not hotspot and spot_ok and score_rules.plain_rate_share:
        share = float(score_rules.plain_rate_share)
        return _plain_presence(
            Factor(
                round(float(calibration.hotspot_rate or 0.0) * share, 1),
                "règles",
                prose.plural_text(
                    Nn_(
                        (
                            "{0} du débit mesuré en hotspot ({1} session(s){2}) : aucune session hors hotspot, "
                            "part du fichier de règles"
                        ),
                        (
                            "{0} du débit mesuré en hotspot ({1} session(s){2}) : aucune session hors hotspot, "
                            "part du fichier de règles"
                        ),
                    ),
                    prose.count_ref(1),
                    prose.native(share, ".0%"),
                    prose.native(calibration.hotspot_rate_samples, ""),
                    prose.native(where(calibration.hotspot_rate_ship), ""),
                ),
            ),
            calibration,
            presence,
        )
    if hotspot and plain_ok:
        return Factor(
            calibration.plain_rate,
            "toi",
            prose.plural_text(
                Nn_(
                    "médiane de {0} session(s) hors hotspot{1} : en hotspot, sûrement plus",
                    "médiane de {0} session(s) hors hotspot{1} : en hotspot, sûrement plus",
                ),
                prose.count_ref(0),
                prose.native(calibration.plain_rate_samples, ""),
                prose.native(where(calibration.plain_rate_ship), ""),
            ),
        )
    return None


def _plain_presence(rate: Factor, calibration: Calibration, presence: float | None) -> Factor:
    """Le débit hors hotspot de référence ramené à la présence de la marchandise visée, jamais au-dessus.

    Le débit d'une session suit la part des astéroïdes qui portent ce que l'on mine : le débit hors hotspot de
    référence (tes sessions hors hotspot, sinon `plain_rate_share` de tes sessions en hotspot) vaut pour la présence
    de ce que tu minais dans ces sessions (`Calibration.plain_presence`). Une marchandise plus rare y ramène le débit
    au prorata, et une marchandise plus fréquente garde le débit de référence.
    La présence vient des fichiers d'a priori, pas de tes sessions : le facteur ramené est « règles » (confiance C).
    `presence` inconnue (None) : rien n'est ramené."""
    reference = calibration.plain_presence
    if rate.value is None or presence is None or not reference or float(presence) >= float(reference):
        return rate
    scale = max(0.0, float(presence)) / float(reference)
    value = round(float(rate.value) * scale, 1)
    if rate.value:
        # la part que porte le facteur est celle du débit arrondi : les options qui reprennent le débit de référence
        # (`candidates._score_options`) le retrouvent exactement
        scale = value / float(rate.value)
    founding = (
        prose.plural_text(
            Nn_(
                "pour ce que tu minais (médiane de {0} session(s))", "pour ce que tu minais (médiane de {0} session(s))"
            ),
            prose.count_ref(0),
            prose.native(calibration.plain_presence_samples, ""),
        )
        if calibration.plain_presence_samples
        else prose.text(N_("de référence (fichier de règles : tes sessions ne disent pas ce qu'elles minaient)"))
    )
    return Factor(
        value,
        "règles",
        prose.text(
            N_(
                "{0} ; ramené à la présence a priori de la marchandise visée hors hotspot : {1} des "
                "astéroïdes, contre {2} {3}"
            ),
            prose.native(rate.detail, ""),
            prose.native(float(presence), ".1%"),
            prose.native(float(reference), ".1%"),
            prose.native(founding, ""),
        ),
        note=prose.text(
            N_(
                "débit hors hotspot jamais mesuré pour cette marchandise : celui de référence, ramené "
                "à sa présence a priori"
            )
        ),
        scale=scale,
    )


def _commodity_hotspot_rate(
    calibration: Calibration, rules: GameRules, commodity: str | None, ring_class: str | None
) -> Factor | None:
    """Le débit d'un hotspot de `commodity` : celui de tes sessions de cette marchandise en hotspot, sinon celui de tes
    autres sessions en hotspot ramené à sa présence ; None sans marchandise ou sans assez de sessions (la médiane de
    toutes tes sessions en hotspot reste alors).

    À défaut de sessions de la marchandise, on corrige le débit des sessions en hotspot de la même classe
    (de toute classe si elles sont trop peu nombreuses) par la présence relative issue de `GameRules.hotspot_prior`.
    Le débit mesuré reste le plafond. La correction par les règles donne la confiance C."""
    if not commodity:
        return None
    minimum = rules.score.min_samples
    # les mêmes sessions que la médiane commune : celles de ton outillage du moment quand elle s'y restreint
    pool = [s for s in calibration.hotspot_sessions if calibration.hotspot_rate_ship is None or s[3]]
    where = _equipment(calibration, rules, calibration.hotspot_rate_ship)
    own = [rate for rate, main, _klass, _mine in pool if main == commodity]
    if len(own) >= minimum:
        return Factor(
            round(median(own), 1),
            "toi",
            prose.plural_text(
                Nn_(
                    "médiane de {0} session(s) de cette marchandise en hotspot{1}",
                    "médiane de {0} session(s) de cette marchandise en hotspot{1}",
                ),
                prose.count_ref(0),
                prose.native(len(own), ""),
                prose.native(where, ""),
            ),
        )
    target = rules.hotspot_prior(ring_class, commodity)
    if target is None:
        return None
    same = [s for s in pool if ring_class is not None and s[2] == ring_class]
    chosen = same if len(same) >= minimum else pool
    raw: list[float] = []
    scaled: list[float] = []
    seen: list[float] = []
    for rate, main, klass, _mine in chosen:
        presence = rules.hotspot_prior(klass, main)
        if not presence:
            continue
        raw.append(rate)
        scaled.append(rate * min(1.0, float(target) / float(presence)))
        seen.append(float(presence))
    if len(scaled) < minimum:
        return None
    classes = (
        prose.text(N_(" sur un anneau de cette classe"))
        if chosen is same
        else prose.text(N_(", toutes classes d'anneau"))
    )
    return Factor(
        round(median(scaled), 1),
        "règles",
        prose.plural_text(
            Nn_(
                (
                    "médiane de {0} session(s) en hotspot{1}{2} ({3} t/h), ajustée selon les relevés de prospection "
                    "pour la cible ({4}) et pour le minerai de référence ({5})"
                ),
                (
                    "médiane de {0} session(s) en hotspot{1}{2} ({3} t/h), ajustée selon les relevés de prospection "
                    "pour la cible ({4}) et pour le minerai de référence ({5})"
                ),
            ),
            prose.count_ref(0),
            prose.native(len(scaled), ""),
            prose.native(classes, ""),
            prose.native(where, ""),
            prose.native(median(raw), ".0f"),
            prose.native(float(target), ".0%"),
            prose.native(median(seen), ".0%"),
        ),
        note=prose.text(
            N_(
                "débit jamais mesuré pour cette marchandise en hotspot : celui de tes autres sessions "
                "en hotspot, ramené à sa présence a priori"
            )
        ),
    )


def fmt_merits(value: float | int | None, *, lang: Lang | None = None) -> str:
    if value is None:
        return "-"
    if lang is not None:
        return lang.quantity(value) if type(value) is int else lang.grouped_decimal(value, 0)
    return f"{value:,.0f}".replace(",", " ")


def measured_text(
    measured: dict[str, Any] | None, *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    """Summarise the historical loop rate separately from the current estimate."""
    if lang is not None:
        return _measured_ui(measured, lang)
    if not measured or measured.get("merits_per_hour") is None:
        return None
    loops = measured.get("loops") or "?"
    text = f"mesuré ici : {fmt_merits(measured['merits_per_hour'])} mérites/h sur tes {loops} boucle(s)"
    if measured.get("merits_per_ton") is not None:
        text += f", {float(measured['merits_per_ton']):.0f} mérites/t payés"
    parts = ["aux prix d'alors", "avec le panier que tu minais"]
    if measured.get("current_rate_attributed") is False:
        parts.append("méthode de ces boucles non établie")
    lost, sold = int(measured.get("lost_tons") or 0), int(measured.get("sold_tons") or 0)
    if lost and sold:
        causes = [
            label
            for key, label in (
                ("backlog_tons", "soute pleine"),
                ("quay_tons", "reliquat à quai"),
                ("carrier_tons", "carrier"),
            )
            if measured.get(key)
        ]
        parts.append(f"{lost} t perdues sur {sold}" + (f" ({', '.join(causes)})" if causes else ""))
    return f"{text}, {', '.join(parts)}"


def hold_text(score: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """Describe the capacity and share used without claiming a sale of the cargo."""
    if lang is not None:
        return _hold_ui(score, lang)
    share, capacity = score.get("demand_share"), score.get("capacity")
    if share is None or not capacity:
        return None
    part = f"{min(1.0, float(share)):.0%}"
    return N_("soute : Paramètres de référence du calcul : capacité retenue {0} t ; part retenue {1}.").format(
        capacity, part
    )


def project_mining_notes(score: Mapping[str, Any], evidence: Mapping[str, Any] | None) -> tuple[list[Any], bool]:
    """Hide an owner-identified loop note without searching stored prose."""
    original = score.get("notes")
    if original is None:
        return [], False
    if not isinstance(original, (list, tuple)):
        return [], True
    notes = list(original)
    if not notes:
        return [], False
    receipt = evidence.get("mining_basket_receipt") if isinstance(evidence, Mapping) else None
    if not isinstance(receipt, Mapping) or type(receipt.get("version")) is not int or receipt["version"] != 1:
        return [], True
    guard = receipt.get("notes_guard")
    if (
        not isinstance(guard, Mapping)
        or guard.get("sale_claim_absent") is not True
        or type(guard.get("count")) is not int
        or guard["count"] != len(notes)
    ):
        return [], True
    proof = receipt.get("loop_note") if isinstance(receipt, Mapping) else None
    if not isinstance(proof, Mapping) or type(proof.get("count")) is not int or proof["count"] != len(notes):
        return [], True
    if "index" not in proof:
        return [], True
    index = proof["index"]
    if index is None:
        return notes, False
    if type(index) is not int or not 0 <= index < len(notes):
        return [], True
    return notes[:index] + notes[index + 1 :], True


def project_candidate_mining_details(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Return a qualified local JSON projection without mutating the stored score."""
    result = dict(candidate)
    evidence = candidate.get("evidence")
    evidence_copy = dict(evidence) if isinstance(evidence, Mapping) else None
    legacy = evidence_copy is None or "mining_basket_receipt" not in evidence_copy

    def project(value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        score = dict(value)
        notes, hidden = project_mining_notes(score, evidence_copy)
        if "notes" in score:
            score["notes"] = notes
            if hidden:
                score["loop_note_unavailable"] = True
        factor = score.get("merits_per_ton")
        if legacy and isinstance(factor, Mapping):
            score["merits_per_ton"] = {**factor, "detail": "", "detail_unavailable": True}
        return score

    if "merit_score" in result:
        result["merit_score"] = project(result["merit_score"])
    if evidence_copy is not None:
        if "merit_score" in evidence_copy:
            evidence_copy["merit_score"] = project(evidence_copy["merit_score"])
        result["evidence"] = evidence_copy
    return result


def describe(score: dict[str, Any] | None, *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """Describe an unbound score, withholding notes whose provenance is not supplied."""
    if not score:
        return None
    projected = dict(score)
    notes = projected.pop("notes", None)
    result = _describe_projected(projected, lang=lang, terms_code=terms_code)
    if notes:
        unavailable = N_("Certains détails du calcul sont indisponibles.")
        return (result + "\n" if result else "") + (lang.tr(unavailable) if lang is not None else unavailable)
    return result


def _describe_projected(
    score: dict[str, Any] | None, *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    """Describe a score whose notes were already projected by its owning caller."""
    if lang is not None:
        return _describe_ui(score, lang, terms_code)
    if not score:
        return None
    lines: list[str] = []
    value = score.get("merits_per_hour")
    confidence = score.get("confidence")
    mining = score.get("merits_per_hour_mining")
    if value is not None:
        lines.append(f"≈ {fmt_merits(value)} mérites/h, confiance {confidence}")
        if confidence in CONFIDENCE_HELP:
            lines.append(CONFIDENCE_HELP[confidence])
    elif mining is not None:
        lines.append(f"≈ {fmt_merits(mining)} mérites/h au minage seul, hors trajet et vente")
    elif score.get("method_unknown"):
        lines.append("site ou méthode de minage à confirmer")
    else:
        lines.append("pas de score : un facteur manque")
    if mining is not None and value is not None and abs(float(mining) - float(value)) > 1.0:
        lines.append(f"dont {fmt_merits(mining)} mérites/h au minage seul (hors trajet et vente)")
    measured = measured_text(score.get("measured"))
    if measured:
        lines.append(measured)
    hold = hold_text(score)
    if hold:
        lines.append(hold)
    rate = score.get("tons_per_hour") or {}
    per_ton = score.get("merits_per_ton") or {}
    lines.append(_factor_line("débit", rate, "t/h"))
    lines.append(_factor_line("valeur", per_ton, "mérites/t"))
    if score.get("activity"):
        bonus = float(score.get("bonus") or 0.0)
        lines.append(
            f"effet : {effect_word(score['activity'])}" + (f", bonus {bonus:+.0%} de ta puissance" if bonus else "")
        )
    vulnerability = float(score.get("vulnerability") or 1.0)
    if vulnerability != 1.0:
        target = score.get("target_power") or "la puissance visée"
        lines.append(
            prose.legacy_decimal_replace(
                f"vulnérabilité : {target} ×{vulnerability:g} sur la vente de minerai", ".", ","
            )
        )
    penalty = score.get("penalty") or {}
    if penalty.get("value") is not None:
        lines.append(_factor_line("pénalités", penalty, "×"))
    elif penalty.get("detail"):
        lines.append(f"pénalités : {penalty['detail']}")
    if score.get("price") is not None:
        lines.append(f"prix retenu : {score['price']} cr/t")
    for note in score.get("notes") or []:
        # une note déjà dite par la ligne d'un facteur (les pénalités non relevées, comptées ou non) ne se répète pas
        if not any(note in line for line in lines):
            lines.append(note)
    return "\n".join(lines)


def _factor_line(
    label: str,
    factor: dict[str, Any],
    unit: str,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    if lang is not None:
        return _factor_ui(label, factor, unit, lang, terms_code)
    value = factor.get("value")
    source = SOURCE_LABELS.get(str(factor.get("source")), None)
    detail = factor.get("detail") or ""
    if value is None:
        return f"{label} : inconnu" + (f" ({detail})" if detail else "")
    text = f"{label} : {value:g} {unit}"
    if source:
        text += f", {source}"
    if detail:
        text += f" ({detail})"
    return text


def confidence_help(code: str | None, *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """Render the received grade; the explicit UI adds the existing configuration caveat."""
    text = CONFIDENCE_HELP.get(code)
    if text is None or lang is None:
        return text
    return lang.tr(CONFIDENCE_C_UI if code == "C" else text)


def source_label(key: str | None, *, lang: Lang | None = None) -> str | None:
    """Translate finite source labels by their keys, never by recognizing stored prose."""
    text = SOURCE_LABELS.get(str(key))
    return lang.tr(text) if text is not None and lang is not None else text


def _display_text(value: Any, lang: Lang, terms_code: str | None) -> str:
    """Only exact producer-owned nodes may render in a new explicit context."""
    if prose.is_owned(value):
        return prose.render(
            value, prose.RankProseContext(lang, terms_code if terms_code is not None else terms.current())
        )
    return str(value)


def _measured_ui(measured: dict[str, Any] | None, lang: Lang) -> str | None:
    if not measured or measured.get("merits_per_hour") is None:
        return None
    raw_loops = measured.get("loops")
    loops = raw_loops or "?"
    singular, plural = Nn_(
        "mesuré ici : {0} mérites/h sur {1} boucle mesurée",
        "mesuré ici : {0} mérites/h sur {1} boucles mesurées",
    )
    template = (
        lang.ntr(singular, plural, raw_loops)
        if type(raw_loops) is int and raw_loops
        else lang.tr(N_("mesuré ici : {0} mérites/h sur {1} boucles mesurées"))
    )
    text = template.format(
        fmt_merits(measured["merits_per_hour"], lang=lang), lang.quantity(loops) if type(loops) is int else loops
    )
    if measured.get("merits_per_ton") is not None:
        text += lang.tr(", {0} mérites/t payés").format(lang.quantity(measured["merits_per_ton"]))
    parts = [lang.tr("aux prix d'alors"), lang.tr("avec le panier que tu minais")]
    if measured.get("current_rate_attributed") is False:
        parts.append(lang.tr("méthode de ces boucles non établie"))
    lost, sold = int(measured.get("lost_tons") or 0), int(measured.get("sold_tons") or 0)
    if lost and sold:
        causes = [
            lang.tr(label)
            for key, label in (
                ("backlog_tons", N_("soute pleine")),
                ("quay_tons", N_("reliquat à quai")),
                ("carrier_tons", N_("carrier")),
            )
            if measured.get(key)
        ]
        parts.append(
            lang.tr("{0} t perdues sur {1}").format(lang.quantity(lost), lang.quantity(sold))
            + (f" ({', '.join(causes)})" if causes else "")
        )
    return lang.tr("{0}, {1}").format(text, ", ".join(parts))


def _hold_ui(score: dict[str, Any], lang: Lang) -> str | None:
    share, capacity = score.get("demand_share"), score.get("capacity")
    if share is None or not capacity:
        return None
    return lang.tr("soute : Paramètres de référence du calcul : capacité retenue {0} t ; part retenue {1}.").format(
        lang.quantity(capacity) if type(capacity) is int else capacity, lang.pct(min(1.0, float(share)), digits=0)
    )


def _factor_ui(label: str, factor: dict[str, Any], unit: str, lang: Lang, terms_code: str | None) -> str:
    # Only the direct renderer's finite labels/units are UI-owned; custom labels stay opaque.
    labels = (N_("débit"), N_("valeur"), N_("pénalités"))
    label = lang.tr(label) if label in labels else label
    unit = lang.tr("mérites/t") if unit == "mérites/t" else unit
    value = factor.get("value")
    source = source_label(factor.get("source"), lang=lang)
    raw_detail = factor.get("detail") or ""
    detail = _display_text(raw_detail, lang, terms_code)
    if value is None:
        return lang.tr("{0} : inconnu").format(label) + (f" ({detail})" if detail else "")
    text = lang.tr("{0} : {1} {2}").format(label, lang.significant(value), unit)
    if source:
        text += f", {source}"
    if detail:
        text += f" ({detail})"
    return text


def _describe_ui(score: dict[str, Any] | None, lang: Lang, terms_code: str | None) -> str | None:
    if not score:
        return None
    lines: list[str] = []
    value, confidence = score.get("merits_per_hour"), score.get("confidence")
    mining = score.get("merits_per_hour_mining")
    if value is not None:
        lines.append(lang.tr("≈ {0} mérites/h, confiance {1}").format(fmt_merits(value, lang=lang), confidence))
        help_text = confidence_help(confidence, lang=lang, terms_code=terms_code)
        if help_text:
            lines.append(help_text)
    elif mining is not None:
        number = fmt_merits(float(mining) if isinstance(mining, str) else mining, lang=lang)
        lines.append(lang.tr("≈ {0} mérites/h au minage seul, hors trajet et vente").format(number))
    elif score.get("method_unknown"):
        lines.append(lang.tr("site ou méthode de minage à confirmer"))
    else:
        lines.append(lang.tr("pas de score : un facteur manque"))
    if mining is not None and value is not None and abs(float(mining) - float(value)) > 1.0:
        lines.append(
            lang.tr("dont {0} mérites/h au minage seul (hors trajet et vente)").format(fmt_merits(mining, lang=lang))
        )
    measured = measured_text(score.get("measured"), lang=lang, terms_code=terms_code)
    if measured:
        lines.append(measured)
    hold = hold_text(score, lang=lang, terms_code=terms_code)
    if hold:
        lines.append(hold)
    lines.append(_factor_line(N_("débit"), score.get("tons_per_hour") or {}, "t/h", lang=lang, terms_code=terms_code))
    value_factor = score.get("merits_per_ton") or {}
    if score.get("method_unknown"):
        value_factor = {**value_factor, "detail": lang.tr("site ou méthode de minage à confirmer")}
    lines.append(_factor_line("valeur", value_factor, N_("mérites/t"), lang=lang, terms_code=terms_code))
    if score.get("activity"):
        effect = terms.term("effect", score["activity"], terms_code)
        line = lang.tr("effet : {0}").format(effect)
        bonus = float(score.get("bonus") or 0.0)
        if bonus:
            line += lang.tr(", bonus {0} de ta puissance").format(lang.pct(bonus, digits=0, signed=True))
        lines.append(line)
    vulnerability = float(score.get("vulnerability") or 1.0)
    if vulnerability != 1.0:
        target = score.get("target_power") or lang.tr("la puissance visée")
        lines.append(
            lang.tr("vulnérabilité : {0} ×{1} sur la vente de minerai").format(target, lang.significant(vulnerability))
        )
    penalty = score.get("penalty") or {}
    if penalty.get("value") is not None:
        lines.append(_factor_line(N_("pénalités"), penalty, "×", lang=lang, terms_code=terms_code))
    elif penalty.get("detail"):
        lines.append(lang.tr("pénalités : {0}").format(_display_text(penalty["detail"], lang, terms_code)))
    if score.get("price") is not None:
        price = score["price"]
        lines.append(lang.tr("prix retenu : {0} cr/t").format(lang.quantity(price) if type(price) is int else price))
    for raw_note in score.get("notes") or []:
        note = _display_text(raw_note, lang, terms_code)
        if not any(note in line for line in lines):
            lines.append(note)
    return "\n".join(lines)
