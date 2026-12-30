# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Onglet Stratégie : où défendre, où attaquer, où pousser la faction suivie, et pourquoi (décision D150).

Deux horloges gouvernent l'espace du joueur. Powerplay tique le jeudi à 07:00 UTC : la marge d'un système avant sa
chute vaut progression × bande, en points de contrôle (CP), et bouge de (renforcement − déstabilisation) ÷ bande entre
deux ticks (mesuré sur EDDN). Le BGS tique chaque jour, système par système : l'influence se partage à 100 %, un conflit
naît de deux factions qui se rejoignent, une faction s'étend au-dessus de 75 % et se retire sous 2,5 %.

Ce module lit ce qu'Emerit a déjà rangé — états Powerplay (`systems`, `pp_observations`), factions (`system_factions`,
`faction_history`, `conflict_history`), dernière table de candidats — et en tire des cartes : un système, ce qui s'y
passe, pourquoi il compte, ce qu'il faut y faire. Tous les seuils viennent de `[powerplay.control]` et `[strategy]`
dans `game_rules.toml`, avec la provenance et les limites des seuils.
Rien ici n'écrit en base.

Le compteur de déstabilisation que le jeu montre porte, dès le tick, l'érosion hebdomadaire (`tick_erosion`), inscrite
d'un bloc : ce n'est pas une déstabilisation ennemie (décision 5 de la refonte, 27 septembre 2026). Tout se calcule sur
la déstabilisation réelle, le compteur moins cette érosion ; l'érosion s'affiche à part et ne s'appelle jamais
déstabilisation ni attaque.

Sous le plancher, le jeu écrit parfois la progression « enroulée » (12 271 en Exploité) : chaque progression lue passe
par `ControlRules.decode_progress` (suivi Powerplay, 29 septembre 2026), et un système sous son plancher se juge sur
ses relevés au lieu d'être écarté ; seule une valeur indécodable reste écartée, et comptée (`unreadable`).

Les cartes, les pages et la page « Au tick » ne sont pas du texte : leurs phrases sont des messages (`msg.Msg`), un
gabarit français et ses arguments typés, que chacun rend dans sa langue. La fenêtre les dit dans la sienne, avec
les termes d'affichage ; un message Discord dans celle de son
salon ; `str()` donne le français, celui du terminal, de la fiche et de la mémoire des alertes. Les messages Discord
choisissent leurs chiffres par clé (`Metric.key`) et taisent tes cibles par la sorte de la raison (`Reason.kind`),
jamais par le mot affiché.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import sys
import threading
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import MappingProxyType
from typing import Any, NamedTuple

from emerit import bgs_goals, contribution, focus, influence, market_selection, terms, tracking
from emerit.bgs import (
    bgs_states,
    faction_key,
    game_word,
    jurisdiction_msg,
    of_name,
    same_faction,
)
from emerit.candidates import carrier_msg, is_chosen, mining_decision_available, ports_followed, site_message
from emerit.i18n import N_, Lang, Nn_
from emerit.msg import (
    DAYS,
    FRENCH,
    HOURS,
    MINUTES,
    SEMICOLON,
    Ago,
    Arg,
    Bound,
    Cap,
    Ctx,
    Date,
    Day,
    DayTime,
    Dur,
    Join,
    Msg,
    Names,
    Num,
    Of,
    Ordinal,
    Pct,
    Plural,
    Pts,
    Rule,
    Sentence,
    Signed,
    States,
    Term,
    say,
)
from emerit.powerplay import (
    canonical_power,
    cycle_id,
    cycle_start,
    focus_name,
    iso_utc,
    parse_timestamp,
    stored_powers,
)
from emerit.rules import (
    PROGRESS_CLAMPED,
    PROGRESS_DECODED,
    PROGRESS_KNOWN,
    PROGRESS_READ,
    PROGRESS_RECOMPUTED,
    PROGRESS_UNREADABLE,
    BgsStrategyRules,
    ControlRules,
    GameRules,
)
from emerit.sheet import Document, Fact, Section, Table, marked_states, marked_term
from emerit.storage import repo, schema

FACTION_META_KEY = "ui:strategy_faction"  # faction suivie choisie dans l'onglet ; vide : celle de l'escadron
FILTERS_META_KEY = "ui:strategy_filters"  # rayon et fenêtre de l'onglet
# les rayons proposés (AL) : par l'écran Stratégie, et par le périmètre propre des envois Discord (décision 8) ; None :
# partout. Leurs mots se traduisent dans la fenêtre (`radius_text`)
RADIUS_CHOICES: tuple[float | None, ...] = (None, 50.0, 100.0, 200.0, 500.0)
EVERYWHERE_WORDS = N_("partout")  # le même mot pour l'écran et pour les envois Discord
LIGHT_YEARS_WORDS = N_("{0} AL")
CONTROLLED_STATES = ("Exploited", "Fortified", "Stronghold")
LOWER_STATE = {"Stronghold": "Fortified", "Fortified": "Exploited", "Exploited": "Unoccupied"}
# les cartes et les pages se rendent à l'affichage (C2) ; le texte du terminal et la fiche restent en français, avec
# les termes du client français
TERMS = "fr"
CONFLICT_STATES = ("War", "CivilWar", "Election")
ATTACK_SIGNS = ("CivilUnrest", "Lockdown", "Bust")
SEVERITIES = ("critique", "élevée", "moyenne", "opportunité", "info")
SEVERITY_WEIGHT = {"critique": 4.0, "élevée": 3.0, "moyenne": 2.0, "opportunité": 2.0, "info": 1.0}
# le mot d'une gravité : la clé de la carte reste celle-ci, la fenêtre et les messages disent ce mot dans leur langue
WHAT_TO_DO = N_("Que faire")  # le titre des actions d'une carte, dans une fiche
SEVERITY_LABELS = {
    "critique": N_("Critique"),
    "élevée": N_("Élevée"),
    "moyenne": N_("Moyenne"),
    "opportunité": N_("Opportunité"),
    "info": N_("Info"),
}
# sections du tableau de bord : clé, titre, horizon ; « {faction} » prend le nom de la faction suivie. « À défendre »
# ne reçoit que des menaces mesurées (sous le plancher, ou sape réelle mesurée dans la fenêtre) et reste la seule
# source des alertes Discord ; « À vérifier sur place », les systèmes réellement sapés dont la chute n'est que projetée.
# Les titres sont marqués pour la traduction : la fenêtre les dit dans sa langue (`section_title`), un message dans
# celle de son salon, le terminal en français
SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("defend_now", N_("À défendre avant le tick"), "urgent"),
    ("verify_now", N_("À vérifier sur place"), "avant le tick"),
    ("attack_now", N_("À faire tomber ce cycle"), "urgent"),
    ("acquire_now", N_("Acquisitions en jeu"), "urgent"),
    ("faction_now", N_("{faction} : urgences BGS"), "urgent"),
    ("defend_later", N_("À consolider"), "moyen terme"),
    ("attack_later", N_("Attaques à préparer"), "moyen terme"),  # Discord garde « à préparer » (share.py)
    ("faction_later", N_("{faction} : à consolider, à conquérir"), "moyen terme"),
)
SECTION_TITLES = {key: title for key, title, _horizon in SECTIONS}
# l'horizon d'une section : sa clé (la couleur de la fenêtre), et son mot dans la langue de qui la montre
HORIZON_LABELS = {"urgent": N_("urgent"), "avant le tick": N_("avant le tick"), "moyen terme": N_("moyen terme")}
# heure du tick BGS d'un système (`tick_estimate`, D155) : un changement d'influence borné à plus de 16 h près ne dit
# presque rien de l'heure ; il en faut deux qui se recoupent, et 60 % des changements utilisables d'accord ; une marge
# de plus de 3 h n'aide plus personne ; un retour à une valeur des 48 dernières heures est un relevé périmé
TICK_INTERVAL_HOURS = 16.0
TICK_MIN_AGREEING = 2
TICK_MIN_SHARE = 0.6
TICK_MAX_MARGIN_HOURS = 3.0
TICK_STALE_HOURS = 48.0
DAY_MINUTES = 1440
CARRIER_MEMORY_DAYS = 14  # un carrier forteresse vu depuis moins longtemps compte encore
PAST_CYCLES = 3
# les progressions qu'Emerit a dû corriger pour juger un système : écrites enroulées (décodées) ou au plus bas que le
# jeu écrive (recalculées depuis les compteurs, ou majorant faute de relevé pour le faire)
CORRECTED = (PROGRESS_DECODED, PROGRESS_RECOMPUTED, PROGRESS_CLAMPED)
# tolérance des comparaisons d'influence : 0,40 − 0,43 vaut −0,02999… en virgule flottante, et une baisse d'exactement
# trois points passait sous le seuil d'alerte de trois points
EPSILON = 1e-9
# deux sortes de cibles système (D157) : d'escadron, partagée dans les messages Discord Powerplay (marquée ★), et perso,
# jamais partagée (☆ dans l'onglet) ; l'onglet les montre toutes deux, toujours, et les relève en priorité
TARGET_LABELS = {"squad": N_("Cible d'escadron"), "perso": N_("Cible perso")}  # la fenêtre les traduit
TARGET_MARKS = {"squad": "★", "perso": "☆"}
# la raison d'une carte de cible, et sa sorte : une raison de cible ne part jamais sur Discord (la ★ dit celle de
# l'escadron, une cible perso ne se dit pas)
TARGET_REASONS = {"squad": N_("Cible d'escadron."), "perso": N_("Cible perso.")}
TARGET_REASON_KINDS = {"squad": "squad_target", "perso": "perso_target"}
# les raisons qui avertissent : un relevé ancien (« stale »), un porte-vaisseaux de forteresse
# (« carrier »), une activité que la règle de la faction suivie écarte (« avoided »). La fenêtre les range parmi les
# avertissements de la carte, jamais coupés, et la facette « Quoi faire » aussi ; leur texte et leur place dans la liste
# des raisons ne changent pas : Discord, qui les lit par leur texte, n'en sait rien
WARNING_REASON_KINDS = ("stale", "carrier", "avoided")
REASON_KINDS = ("squad_target", "perso_target", "pinned", *WARNING_REASON_KINDS, "other")
WARNING_SIGN = "⚠"  # le signe d'un avertissement (proposition, 6.2), devant une raison qui avertit
# les mots des comptes de ta puissance (décision 5) : la tuile de l'onglet, les messages Discord et la ligne de
# commande disent les mêmes, et chaque nombre de « à défendre », « à vérifier sur place » est le compte de la liste du
# même nom ; la fenêtre et chaque salon les disent dans leur langue, le terminal en français
DEFEND_WORDS = N_("{0} à défendre")
VERIFY_WORDS = N_("{0} à vérifier sur place")
# « déstabilisés sur 24 h » se compte sur toute la puissance, hors rayon : ce n'est le compte d'aucune liste, et il
# le dit
UNDERMINED_WORDS = N_("toute la puissance, déstabilisés sur {0} h : {1}")
# la sape récente ne se compte que sur un relevé frais (`stale_hours`), comme sur les cartes
UNMEASURED_WORDS = N_("toute la puissance, déstabilisés sur {0} h : non mesuré, aucun relevé de moins de {1} h")
TOTALS_WORDS = N_("renforcement {0}, déstabilisation réelle {1}, érosion du tick {2} pts")
# le territoire de la puissance : sur une base vide, jamais « 0 systèmes () » (relevé du 28/09/2026)
SYSTEMS_WORDS = N_("{0} systèmes ({1})")
SYSTEMS_BARE_WORDS = N_("{0} systèmes")
ONE_SYSTEM_WORDS = N_("1 système ({0})")
NO_SYSTEM_WORDS = N_("aucun système relevé")
POWER_WIDE_WORDS = N_("toute la puissance : {0} sous le plancher, {1} en chute projetée au tick")
# l'avertissement de la faction suivie (décision 6) vit dans `bgs`, que la fiche partage : la carte le dit toujours,
# sur une ligne jamais coupée, dans la langue de qui la montre


def _bgs_fact_list(raw: Any) -> tuple[str, ...] | None:
    """Keep exact observed keys without making malformed JSON imply an empty state."""
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
        return None
    return tuple(values)


def bgs_facts(conn: sqlite3.Connection, rules: GameRules, address: int, now: datetime) -> bgs_goals.BgsFacts | None:
    """Read one system's public BGS facts, preserving field-specific unknown provenance."""
    system = conn.execute(
        "SELECT name, controlling_faction FROM systems WHERE system_address = ?", (address,)
    ).fetchone()
    if system is None:
        return None
    rows = conn.execute(
        "SELECT faction, influence, state, active_states, pending_states, recovering_states, observed_at, source"
        " FROM system_factions WHERE system_address = ? ORDER BY faction",
        (address,),
    ).fetchall()
    details = repo.faction_details(conn, (str(row["faction"]) for row in rows))
    factions: list[bgs_goals.FactionFacts] = []
    evidence: list[bgs_goals.Evidence] = []
    missing: list[str] = []

    def fresh(proof: bgs_goals.Evidence | None) -> bool:
        if (
            proof is None
            or proof.quality != "observation"
            or not proof.last_seen_at
            or not proof.source
            or rules.bgs_goals.stale_hours is None
        ):
            return False
        try:
            age = (now - parse_timestamp(proof.last_seen_at)).total_seconds() / 3600
        except (ValueError, TypeError):
            return False
        return 0 <= age <= rules.bgs_goals.stale_hours

    for row in rows:
        name = str(row["faction"])
        proof = bgs_goals.Evidence(
            f"faction:{name}", row["source"], row["observed_at"], row["observed_at"], "observation"
        )
        evidence.append(proof)
        phase_lists = tuple(
            _bgs_fact_list(row[key]) for key in ("active_states", "pending_states", "recovering_states")
        )
        states_proof = proof
        if any(values is None for values in phase_lists):
            states_proof = bgs_goals.Evidence(
                f"states:{name}",
                row["source"],
                row["observed_at"],
                row["observed_at"],
                "missing",
                ("malformed_states",),
            )
            evidence.append(states_proof)
            missing.append(f"states:{name}")
        influence = row["influence"]
        if (
            isinstance(influence, bool)
            or not isinstance(influence, int | float)
            or not math.isfinite(influence)
            or not 0 <= influence <= 1
        ):
            influence = None
            missing.append(f"influence:{name}")
        allegiance, government = details.get(name, (None, None))
        retained = bgs_goals.Evidence(
            f"identity:{name}", quality="retained", reason_codes=("field_specific_provenance_missing",)
        )
        history = conn.execute(
            "SELECT controlling, first_seen_at, last_seen_at, source FROM faction_history"
            " WHERE system_address = ? AND faction = ? ORDER BY last_seen_at DESC, history_id DESC LIMIT 1",
            (address, name),
        ).fetchone()
        control = (
            bgs_goals.Evidence(
                f"control:{name}", history["source"], history["first_seen_at"], history["last_seen_at"], "observation"
            )
            if history is not None and history["last_seen_at"] == row["observed_at"]
            else bgs_goals.Evidence(
                f"control:{name}", quality="retained", reason_codes=("field_specific_provenance_missing",)
            )
        )
        controlling = (
            bool(history["controlling"])
            if history is not None and fresh(control)
            else (name == system["controlling_faction"] if system["controlling_faction"] else None)
        )
        factions.append(
            bgs_goals.FactionFacts(
                name,
                influence,
                row["state"],
                *(values or () for values in phase_lists),
                controlling,
                government,
                allegiance,
                proof,
                states_proof,
                retained,
                control,
                retained,
            )
        )
    by_name = {faction.name: faction for faction in factions}
    conflict_rows = conn.execute(
        "SELECT * FROM conflict_history WHERE system_address = ? ORDER BY last_seen_at DESC, history_id DESC",
        (address,),
    )
    seen: set[tuple[str, str]] = set()
    conflicts: list[bgs_goals.ConflictFacts] = []
    for row in conflict_rows:
        pair = tuple(sorted((str(row["faction1"]), str(row["faction2"]))))
        if pair in seen:
            continue
        seen.add(pair)
        proof = bgs_goals.Evidence(
            f"conflict:{row['history_id']}", row["source"], row["first_seen_at"], row["last_seen_at"], "observation"
        )
        evidence.append(proof)
        status, received_type = row["status"], row["war_type"]
        knowledge = rules.bgs_goals.conflict_state(received_type or "")
        state = knowledge.key if knowledge is not None else None
        current = fresh(proof) and knowledge is not None
        for name in pair:
            faction = by_name.get(name)
            if faction is None or not fresh(faction.states_evidence):
                current = False
                continue
            phase = (
                faction.active
                if status == "active"
                else faction.pending
                if status == "pending"
                else faction.recovering
                if status == "recovering"
                else ()
            )
            try:
                superseded = parse_timestamp(proof.last_seen_at) < parse_timestamp(faction.states_evidence.last_seen_at)
            except (ValueError, TypeError):
                superseded = True
            if state not in phase or superseded:
                current = False
        conflicts.append(
            bgs_goals.ConflictFacts(
                row["faction1"],
                row["faction2"],
                received_type,
                status,
                row["stake1"],
                row["stake2"],
                row["won_days1"],
                row["won_days2"],
                proof,
                bool(current),
            )
        )
    locations = tuple(
        bgs_goals.LocationFacts(
            str(row["market_id"]),
            row["station_name"] or str(row["market_id"]),
            row["body_name"],
            row["controlling_faction"],
            _bgs_fact_list(row["services"]) or (),
            bgs_goals.Evidence(
                f"owner:{row['market_id']}", quality="retained", reason_codes=("field_specific_provenance_missing",)
            ),
            bgs_goals.Evidence(
                f"services:{row['market_id']}", quality="retained", reason_codes=("field_specific_provenance_missing",)
            ),
        )
        for row in conn.execute(
            "SELECT market_id, station_name, body_name, controlling_faction, services FROM stations"
            " WHERE system_address = ? AND is_carrier = 0 ORDER BY station_name, market_id",
            (address,),
        )
    )
    facts = bgs_goals.BgsFacts(
        address,
        system["name"] or str(address),
        system["controlling_faction"],
        tuple(factions),
        tuple(conflicts),
        locations,
        tuple(missing),
        tuple(evidence),
    )
    stamp = hashlib.sha256(
        json.dumps(asdict(facts), sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()
    return replace(facts, facts_stamp=stamp)


# --- préférences -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Prefs:
    """Ce que l'onglet regarde : ta puissance, la faction suivie, tes cibles, ton rayon d'action et ta fenêtre."""

    power: str
    faction: str | None = None
    target_powers: frozenset[str] = frozenset()
    target_systems: frozenset[int] = frozenset()  # toutes les cibles système, d'escadron et perso
    squad_systems: frozenset[int] = frozenset()  # celles de l'escadron (D157)
    radius_ly: float | None = None
    window_hours: int = 24
    reference: tuple[float, float, float] | None = None
    reference_name: str | None = None


def read_filters(conn: sqlite3.Connection, rules: GameRules) -> dict[str, Any]:
    """Rayon (al, None = partout) et fenêtre (h) mémorisés par l'onglet ; valeurs par défaut sinon."""
    default = {"radius_ly": None, "window_hours": rules.strategy.default_window_hours}
    raw = repo.get_meta(conn, FILTERS_META_KEY)
    if not raw:
        return default
    try:
        data = json.loads(raw)
    except ValueError:
        return default
    radius = data.get("radius_ly") if isinstance(data, dict) else None
    window = data.get("window_hours") if isinstance(data, dict) else None
    return {
        "radius_ly": float(radius) if isinstance(radius, int | float) and radius > 0 else None,
        "window_hours": int(window) if window in rules.strategy.windows_hours else default["window_hours"],
    }


def resolve_faction(conn: sqlite3.Connection, text: str | None) -> str | None:
    """Nom exact d'une faction connue localement pour un nom saisi (« MA Corp » -> « M.A. Corp. »), ou None."""
    wanted = (text or "").strip()
    if not wanted:
        return None
    key = faction_key(wanted)
    indexed = conn.execute("PRAGMA user_version").fetchone()[0] >= schema.FACTION_LOOKUP_VERSION
    if indexed:
        exact = (
            "SELECT faction FROM system_factions WHERE faction_key=? AND faction=? UNION ALL "
            "SELECT faction FROM system_factions WHERE faction_key IS NULL AND faction=? LIMIT 1"
        )
        row = conn.execute(exact, (key, wanted, wanted)).fetchone()
    else:
        row = conn.execute("SELECT faction FROM system_factions WHERE faction = ? LIMIT 1", (wanted,)).fetchone()
    if row is not None:
        return str(row[0])
    if not key:
        return None
    conn.create_function("emerit_faction_key", 1, faction_key, deterministic=True)
    if indexed:
        # Rows inserted by a plain SQL producer may still lack a lookup key.
        matches = (
            "SELECT faction FROM system_factions WHERE faction_key=? UNION ALL "
            "SELECT faction FROM system_factions WHERE faction_key IS NULL AND emerit_faction_key(faction)=?"
        )
        bindings = (key, key)
    else:
        matches = "SELECT faction FROM system_factions WHERE emerit_faction_key(faction)=?"
        bindings = (key,)
    row = conn.execute(
        f"SELECT faction FROM ({matches}) GROUP BY faction ORDER BY COUNT(*) DESC, faction DESC LIMIT 1",
        bindings,
    ).fetchone()
    return str(row[0]) if row is not None else None


def followed_faction(conn: sqlite3.Connection) -> tuple[str, str | None]:
    """(nom saisi, nom résolu) de la faction suivie : celle choisie dans l'onglet, sinon celle de ton escadron."""
    typed = (repo.get_meta(conn, FACTION_META_KEY) or "").strip()
    if not typed:
        typed = (repo.get_meta(conn, repo.SQUADRON_META_KEYS["faction"]) or "").strip()
    return typed, resolve_faction(conn, typed)


def load_prefs(
    conn: sqlite3.Connection,
    rules: GameRules,
    power: str,
    reference_name: str | None,
    *,
    faction: str | None = None,
    radius_ly: float | None = None,
    window_hours: int | None = None,
) -> Prefs:
    """Préférences mémorisées de l'onglet (faction suivie, cibles, rayon, fenêtre), surchargées par les arguments ;
    pour la ligne de commande, qui n'a pas le cache du moteur."""
    filters = read_filters(conn, rules)
    targets = repo.strategy_targets(conn)
    systems = repo.target_systems(conn)
    chosen = resolve_faction(conn, faction) if faction else followed_faction(conn)[1]
    reference = None
    if reference_name:
        row = repo.system_by_name(conn, reference_name)
        if row is not None and row["x"] is not None:
            reference = (float(row["x"]), float(row["y"]), float(row["z"]))
    window = window_hours if window_hours in rules.strategy.windows_hours else filters["window_hours"]
    return Prefs(
        power=power,
        faction=chosen,
        target_powers=frozenset(str(row["target_key"]) for row in targets if row["kind"] == "power"),
        target_systems=frozenset(systems),
        squad_systems=frozenset(address for address, kind in systems.items() if kind == "squad"),
        radius_ly=radius_ly if radius_ly is not None else filters["radius_ly"],
        window_hours=int(window),
        reference=reference,
        reference_name=reference_name,
    )


def radius_text(value: float | None, translate: Any = None) -> str:
    """« partout », « 50 AL » : un rayon des listes de l'écran Stratégie et des envois Discord, dans la langue voulue
    (`translate`, le français sinon)."""
    say = translate or _same
    return str(say(EVERYWHERE_WORDS)) if not value else str(say(LIGHT_YEARS_WORDS)).format(int(value))


def zone_extras(conn: sqlite3.Connection, *factions: str | None) -> set[int]:
    """Systèmes que l'historique doit suivre en plus de la zone de ta puissance : ceux où chaque faction donnée est
    présente — celle de l'écran Stratégie et celle des messages Discord (décision 8), qui peuvent différer —, et tes
    cibles système, d'escadron ou perso, où qu'elles soient."""
    extras = set(repo.target_systems(conn))
    for faction in dict.fromkeys(name for name in factions if name):
        extras |= {
            int(row[0])
            for row in conn.execute("SELECT system_address FROM system_factions WHERE faction = ?", (faction,))
        }
    return extras


# --- lecture des systèmes ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class Obs:
    """Un relevé Powerplay du cycle : compteurs cumulés depuis le tick, et progression jugée (`ControlRules.settle`)."""

    at: datetime
    reinforcement: float | None
    undermining: float | None
    progress: float | None = None
    status: str = ""
    state: str | None = None


@dataclass(slots=True)
class PPSystem:
    address: int
    name: str
    position: tuple[float, float, float] | None
    power: str | None
    state: str | None
    progress: float | None
    reinforcement: float | None
    undermining: float | None
    observed_at: datetime | None
    cycle: int | None
    state_since: datetime | None
    powers: tuple[str, ...]
    conflict: dict[str, float]
    population: int | None
    faction: str | None
    government: str | None
    # la progression telle que le jeu l'a écrite : lue, décodée (enroulée sous le plancher), bornée au plus bas que le
    # jeu écrive (recalculée depuis les compteurs du cycle, ou un majorant faute de relevé pour le faire), illisible ou
    # absente (`rules.PROGRESS_*`)
    progress_status: str = ""
    pp_source: str | None = None


@dataclass(slots=True)
class Reading:
    """Ce que disent les compteurs d'un système : marge, déstabilisation et renforcement récents, projection au tick.
    Toute déstabilisation est réelle : le compteur du jeu moins l'érosion du tick (`erosion`), qui n'entre dans aucun
    rythme."""

    band: float
    margin: float  # CP au-dessus du plancher ; négatif : sous le plancher
    current: bool  # relevé du cycle courant
    age_hours: float
    undermining: float | None = None  # sape réelle du cycle, jusqu'au relevé
    erosion: float | None = None  # érosion hebdomadaire inscrite au compteur de sape au tick : jamais une sape
    window_undermining: float | None = None
    window_reinforcement: float | None = None
    window_covered: float | None = None  # heures couvertes par la fenêtre
    window_estimated: bool = False  # début de fenêtre interpolé entre deux relevés (`tracking.counter_at`)
    pace: float | None = None  # CP de sape nette par heure (positif : le système perd)
    pace_source: str = ""
    hours_left: float = 0.0  # du dernier relevé au tick
    projected: float = 0.0  # marge projetée au tick au rythme `pace`
    until_floor: float | None = None  # heures avant d'épuiser la marge au rythme `pace` (0 : déjà sous le plancher)
    # la progression écrite au plus bas que le jeu écrive, sans relevé du cycle pour la recalculer : la marge est un
    # majorant (la vraie est au plus celle-là)
    bound: bool = False
    incomplete: bool = False
    counter: float | None = None  # Raw undermining, including any tick erosion.

    @property
    def can_compare(self) -> bool:
        return not self.incomplete and self.erosion is not None

    def as_dict(self) -> dict[str, Any]:
        # The internal margin fallback still ranks risks, but is not a forecast.
        result = asdict(self)
        if self.current and not self.can_compare:
            result["projected"] = None
        return result


class Metric(NamedTuple):
    """Un chiffre clé d'une carte : sa clé, par laquelle les messages Discord choisissent les leurs (« margin »,
    « recent », « cycle », « at_tick », « reinforce », « undermine », « useful », « effort » qui ne part jamais,
    « influence », « second », « controller », « last_tick », « week », « states », « race »), son libellé et sa
    valeur, rendus par qui la montre."""

    key: str
    label: Any  # Msg, ou le nom d'une puissance
    value: Any  # Msg ou argument typé


class Reason(NamedTuple):
    """Une raison d'une carte : sa sorte (`REASON_KINDS` ; une raison de cible ne part jamais sur Discord, une raison
    qui avertit se range parmi les avertissements de la fenêtre) et son texte, rendu par qui la montre."""

    kind: str
    text: Any  # Msg ou argument typé


def as_reason(item: Any) -> Reason:
    """Une raison telle qu'une carte la garde : un `Reason`, sa paire (une carte relue en JSON), ou le texte seul d'une
    raison d'avant les sortes (« other »)."""
    if isinstance(item, Reason):
        return item
    if isinstance(item, list | tuple) and len(item) == 2:
        return Reason(str(item[0]), item[1])
    return Reason("other", item)


def split_reasons(card: Mapping[str, Any]) -> tuple[list[Reason], list[Reason]]:
    """Les raisons d'une carte en deux listes, chacune dans son ordre : celles qui avertissent (`WARNING_REASON_KINDS`),
    que la fenêtre et la facette « Quoi faire » montrent avec les avertissements, et les autres."""
    reasons = [as_reason(item) for item in card.get("reasons") or []]
    warned = [reason for reason in reasons if reason.kind in WARNING_REASON_KINDS]
    return warned, [reason for reason in reasons if reason.kind not in WARNING_REASON_KINDS]


@dataclass(slots=True)
class Card:
    """Une carte du tableau de bord : un système, ce qui s'y passe, pourquoi, quoi faire. Ses textes sont des messages
    (`msg.Msg`) rendus par qui la montre ; `str()` en donne le français."""

    key: str
    section: str
    address: int
    name: str
    severity: str
    priority: float
    headline: Msg
    badges: list[Any] = field(default_factory=list)  # Msg, terme ou nom
    metrics: list[Metric] = field(default_factory=list)
    reasons: list[Reason] = field(default_factory=list)
    actions: list[Any] = field(default_factory=list)
    private_actions: list[Any] = field(default_factory=list)
    distance_ly: float | None = None
    observed_at: str | None = None
    age_hours: float | None = None
    pinned: bool = False  # une cible système, d'escadron ou perso : toujours montrée
    target: str | None = None  # sa sorte : « squad », « perso » (D157)
    power: str | None = None
    state: str | None = None
    kind: str = "powerplay"  # powerplay, acquisition, bgs
    need_cp: float | None = None  # effort chiffré (CP)
    need_merits: float | None = None  # le même effort en mérites, sert à l'estimation en heures
    effort_activity: str | None = None  # type d'activité Powerplay de cet effort
    bgs_tick: str | None = None  # heure UTC estimée du tick BGS du système (« 14:20 »)
    bgs_tick_margin: float | None = None  # sa marge, en heures
    margin_cp: float | None = None  # marge restante (CP) : l'ordre de « À vérifier sur place »
    # règle de la faction suivie (décision 6) : la faction qui fait la loi ici quand tuer y est un crime, ses
    # avertissements (jamais coupés) et leur explication, les activités écartées de la consigne et de l'effort
    jurisdiction: str | None = None
    warnings: list[Any] = field(default_factory=list)
    jurisdiction_help: Any = None
    avoided: list[str] = field(default_factory=list)
    # la valeur nue de ses chiffres, par clé de `Metric` (points, part, heures) : le tri des pages « Tout voir » ; les
    # messages Discord n'en lisent rien
    raw: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """La carte en dictionnaire, ses messages, ses `Metric` et ses `Reason` gardés tels quels (un `Msg` copié se
        donne lui-même)."""
        return asdict(self)


def public_actions(card: Card | Mapping[str, Any]) -> list[Any]:
    """Actions derived from public facts and rules, safe for a message's public projection."""
    return list(card.actions if isinstance(card, Card) else card.get("actions") or [])


def local_actions(card: Card | Mapping[str, Any]) -> list[Any]:
    """Local instructions include personal candidate plans before the ordinary public instructions."""
    private = card.private_actions if isinstance(card, Card) else card.get("private_actions") or []
    return [*private, *public_actions(card)]


def without_personal_estimates(view: Mapping[str, Any], stamp: str) -> dict[str, Any]:
    """Keep public cards while withdrawing estimates invalidated by a saved choice."""

    def clean(card: Mapping[str, Any]) -> dict[str, Any]:
        metrics = [
            metric
            for metric in card.get("metrics") or []
            if (metric.get("key") if isinstance(metric, Mapping) else getattr(metric, "key", None)) != "effort"
        ]
        raw = {key: value for key, value in (card.get("raw") or {}).items() if key != "effort"}
        return {**card, "private_actions": [], "metrics": metrics, "raw": raw}

    sections = [
        {**section, "cards": [clean(card) for card in section.get("cards") or []]}
        for section in view.get("sections") or []
    ]
    cards = {card["key"]: card for section in sections for card in section["cards"]}
    targets = []
    for target in view.get("targets") or []:
        card = cards.get(target.get("card"))
        actions = public_actions(card) if card is not None else []
        targets.append({**target, "action": actions[0] if actions else None})
    return {
        **view,
        "market_selection_stamp": stamp,
        "market_selection_pending": True,
        "sections": sections,
        "targets": targets,
    }


def _run_uses_selection(run: Any, selection: market_selection.Snapshot) -> bool:
    if run is None:
        return False
    parameters = run["parameters"]
    if isinstance(parameters, str):
        try:
            parameters = json.loads(parameters)
        except (TypeError, ValueError):
            return False
    return isinstance(parameters, dict) and parameters.get(market_selection.PARAMETER) == selection.stamp


def target_kind(prefs: Prefs, address: int) -> str | None:
    """Sorte de cible d'un système : « squad » (d'escadron), « perso », ou None."""
    if address not in prefs.target_systems:
        return None
    return "squad" if address in prefs.squad_systems else "perso"


def target_mark(kind: str | None) -> str:
    """« ★ » d'une cible d'escadron, « ☆ » d'une cible perso, suivi d'une espace ; rien sinon."""
    return f"{TARGET_MARKS[kind]} " if kind in TARGET_MARKS else ""


def _target_label(prefs: Prefs, address: int) -> str:
    """Le mot (à traduire) de la sorte de cible d'un système."""
    return TARGET_LABELS[target_kind(prefs, address) or "perso"]


def _target_reason(prefs: Prefs, address: int) -> Reason:
    """« Cible d'escadron. », « Cible perso. » : une raison de sa sorte, qui ne part jamais sur Discord."""
    kind = target_kind(prefs, address) or "perso"
    return Reason(TARGET_REASON_KINDS[kind], Msg(TARGET_REASONS[kind]))


# les nombres et durées du texte français (terminal, fiche) : ceux des messages, rendus en français
def _num(value: float | int | None) -> str:
    """Entier à la française, milliers séparés par une espace fine insécable ; « ? » si inconnu."""
    return str(Num(value))


def _signed(value: float) -> str:
    return str(Signed(value))


def _pct(value: float | None, digits: int = 1) -> str:
    """Fraction en pourcentage à la française (0,462 -> « 46,2 % »), le signe moins de `_signed`."""
    return str(Pct(value, digits))


def _points(value: float | None) -> str:
    """Écart d'influence en points (0,031 -> « 3,1 pts »), signé."""
    return str(Pts(value))


def _hours(value: float) -> str:
    """Durée courte : « 45 min », « 6 h », « 2 j 14 h ». L'arrondi se fait avant le découpage et reporte sur
    l'unité du dessus : « 1 h » et « 4 j », jamais « 60 min » ni « 3 j 24 h »."""
    return str(Dur(value))


def _age(hours: float | None) -> str:
    """« il y a 45 min », « il y a 6 h », « il y a 3 j » : comme `_hours`, l'arrondi se fait avant le découpage,
    « il y a 1 h » à 59,7 min et « il y a 2 j » à 47,6 h, jamais « 60 min » ni « 48 h »."""
    return str(Ago(hours))


def _age_fine(hours: float | None) -> str:
    """« il y a 1 h 43 » : l'âge du dernier relevé tel que le dit l'encadré de la fiche (`track_view.age_fine`), à la
    minute sous `tracking.FINE_AGE_HOURS` ; sinon comme `_age`. Le document de la fiche dit le même âge que lui."""
    return str(Ago(hours, fine=True))


def _same(text: str) -> str:
    return text


def undermined_msg(summary: Mapping[str, Any], window_hours: Any) -> Msg:
    """« toute la puissance, déstabilisés sur 24 h : 3 », comptés sur la déstabilisation réelle et sur toute la
    puissance (le rayon ne le réduit pas, d'où son libellé), sur les seuls relevés frais (`fresh_hours`, le
    `stale_hours` des règles) ; « non mesuré » quand aucun relevé frais de ta puissance ne mesure de fenêtre : un zéro y
    dirait « personne n'attaque » quand il veut dire « je ne sais pas »."""
    if not summary.get("measured") and summary.get("missing_basis"):
        return Msg(N_("déstabilisation sur {0} h non mesurée, aucune référence pour l'érosion"), window_hours)
    if not summary.get("measured") and summary.get("incomplete"):
        return Msg(N_("déstabilisation sur {0} h non mesurée, compteurs incomplets"), window_hours)
    if summary.get("restricted"):
        if not summary.get("measured"):
            return Msg(
                N_("déstabilisation sur {0} h non mesurée, aucun relevé de moins de {1} h"),
                window_hours,
                Num(summary.get("fresh_hours")),
            )
        return Msg(N_("systèmes suivis déstabilisés sur {0} h : {1}"), window_hours, Num(summary.get("undermined")))
    if not summary.get("measured"):
        return Msg(UNMEASURED_WORDS, window_hours, Num(summary.get("fresh_hours")))
    return Msg(UNDERMINED_WORDS, window_hours, Num(summary.get("undermined")))


def undermined_text(summary: Mapping[str, Any], window_hours: Any, lang: Lang = FRENCH) -> str:
    return undermined_msg(summary, window_hours).render(lang)


def totals_text(summary: Mapping[str, Any], lang: Lang = FRENCH) -> str:
    """Format the measured counters for the selected system."""
    numbers = (Num(summary.get(key)) for key in ("reinforcement", "undermining", "erosion"))
    return Msg(TOTALS_WORDS, *numbers).render(lang)


def systems_msg(count: int, by_state: Mapping[str, int]) -> Msg:
    """« 2036 systèmes (Exploité 1517, Consolidé 350, Défendu 169) », « 1 système (Défendu 1) », ou « aucun système
    relevé » : jamais de parenthèses vides ni de pluriel pour un seul système."""
    states = [Join((Term("pp_state", s), n), " ") for s, n in sorted(by_state.items()) if n]
    if not count:
        return Msg(NO_SYSTEM_WORDS)
    if count == 1 and states:
        return Msg(ONE_SYSTEM_WORDS, Join(states))
    if not states:
        return Msg(SYSTEMS_BARE_WORDS, count)
    return Msg(SYSTEMS_WORDS, count, Join(states))


def systems_text(count: int, by_state: Mapping[str, int], lang: Lang, code: str | None) -> str:
    """`systems_msg` dans une langue, ses termes dans ceux du client `code`."""
    return systems_msg(count, by_state).render(lang, code)


def power_wide_msg(summary: Mapping[str, Any]) -> Msg:
    """Les totaux de toute la puissance, hors rayon et capitale exclue, libellés comme tels."""
    template = (
        N_("périmètre suivi : {0} sous le plancher, {1} en chute projetée au tick")
        if summary.get("restricted")
        else POWER_WIDE_WORDS
    )
    return Msg(template, summary.get("below_floor", 0), summary.get("falling", 0))


def power_wide_text(summary: Mapping[str, Any], lang: Lang = FRENCH) -> str:
    return power_wide_msg(summary).render(lang)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_timestamp(value)
    except ValueError:
        return None


def _loads(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


def _pp_state(state: str | None) -> str:
    """Un état Powerplay dans les termes du texte français (fiche, terminal) : « Défendu »."""
    return terms.term("pp_state", state, TERMS)


def _state(state: str | None) -> Term:
    """Un état Powerplay dans une carte ou une page, rendu dans les termes de qui la montre."""
    return Term("pp_state", state)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    return found.fetchone() is not None


def _pp_system(row: sqlite3.Row, control: ControlRules) -> PPSystem:
    """Un système tel que la table `systems` le garde, sa progression décodée (`ControlRules.progress_status`)."""
    position = (
        (float(row["x"]), float(row["y"]), float(row["z"]))
        if row["x"] is not None and row["y"] is not None and row["z"] is not None
        else None
    )
    conflict: dict[str, float] = {}
    for entry in _loads(row["conflict_progress"]) or []:
        if isinstance(entry, dict) and isinstance(entry.get("ConflictProgress"), int | float):
            name = canonical_power(entry.get("Power"))
            if name:
                conflict[name] = float(entry["ConflictProgress"])
    powers = tuple(str(canonical_power(p) or p) for p in (_loads(row["powers"]) or []) if isinstance(p, str))
    progress, status = control.progress_status(row["powerplay_state"], row["control_progress"])
    return PPSystem(
        address=int(row["system_address"]),
        name=str(row["name"] or row["system_address"]),
        position=position,
        power=canonical_power(row["controlling_power"]),
        state=row["powerplay_state"],
        progress=progress,
        reinforcement=row["reinforcement"],
        undermining=row["undermining"],
        observed_at=_parse(row["pp_observed_at"]),
        cycle=int(row["cycle_id"]) if row["cycle_id"] is not None else None,
        state_since=_parse(row["pp_state_since"]),
        powers=powers,
        conflict=conflict,
        population=int(row["population"]) if row["population"] is not None else None,
        faction=row["controlling_faction"],
        government=row["government"],
        progress_status=status,
        pp_source=row["pp_source"],
    )


def _present(system: PPSystem) -> frozenset[str] | None:
    """Les puissances présentes dans le système (`powers` et progression d'acquisition) ; None sans aucune connue."""
    if not system.powers and not system.conflict:
        return None
    return frozenset((*system.powers, *system.conflict))


SYSTEM_COLUMNS = (
    "system_address, name, x, y, z, controlling_power, powerplay_state, powers, control_progress, reinforcement,"
    " undermining, conflict_progress, pp_state_since, pp_observed_at, cycle_id, population, controlling_faction,"
    " government, pp_source"
)


def _load_systems(
    conn: sqlite3.Connection,
    power: str,
    control: ControlRules,
    support_ranges: Mapping[str, float],
    address: int | None,
) -> dict[int, PPSystem]:
    """Systèmes tenus par une puissance, et systèmes inoccupés où ta puissance court une acquisition."""
    query = (
        f"SELECT {SYSTEM_COLUMNS} FROM systems WHERE (controlling_power IS NOT NULL"
        " OR (conflict_progress IS NOT NULL AND conflict_progress LIKE ?))"
    )
    params: tuple[Any, ...] = (f"%{power}%",)
    if address is not None:
        center = conn.execute(
            "SELECT x, y, z, powerplay_state FROM systems WHERE system_address = ?", (address,)
        ).fetchone()
        if center is None or any(value is None for value in center[:3]):
            query += " AND system_address = ?"
            params += (address,)
        else:
            # Include the target's own reach and the furthest possible other supporter of each dependent.
            reach = support_ranges.get(center[3], 0) + max(support_ranges.values(), default=0)
            query += " AND x BETWEEN ? AND ? AND y BETWEEN ? AND ? AND z BETWEEN ? AND ?"
            params += tuple(bound for axis in center[:3] for bound in (axis - reach, axis + reach))
    rows = conn.execute(query, params).fetchall()
    return {int(row["system_address"]): _pp_system(row, control) for row in rows}


def _load_series(
    conn: sqlite3.Connection, cycle: int, control: ControlRules, address: int | None = None
) -> dict[int, list[Obs]]:
    """Relevés Powerplay du cycle courant, système par système (ou du seul `address`), dans l'ordre du temps,
    progressions jugées ensemble (`ControlRules.settle` : décodées, recalculées quand le jeu les écrit au plus bas)."""
    raw: dict[int, list[tuple[datetime, Any, Any, Any, Any]]] = defaultdict(list)
    query = (
        "SELECT system_address, observed_at, reinforcement, undermining, control_progress, powerplay_state"
        " FROM pp_observations WHERE cycle_id = ?"
    )
    params: tuple[Any, ...] = (cycle,)
    if address is not None:
        query += " AND system_address = ?"
        params = (cycle, int(address))
    for row in conn.execute(query + " ORDER BY system_address, observed_at", params):
        moment = _parse(row[1])
        if moment is not None:
            raw[int(row[0])].append((moment, row[2], row[3], row[4], row[5]))
    series: dict[int, list[Obs]] = defaultdict(list)
    for key, rows in raw.items():
        judged = control.settle([(state, progress, r, u) for _at, r, u, progress, state in rows])
        series[key] = [
            Obs(at, r, u, value, status, state)
            for (at, r, u, _progress, state), (value, status) in zip(rows, judged, strict=True)
        ]
    return series


def _settle_system(system: PPSystem, series: Sequence[Obs], control: ControlRules, cycle: int) -> None:
    """Un système dont le dernier état (table `systems`) porte une progression écrite au plus bas que le jeu écrive :
    recalculée depuis les compteurs, avec les relevés de son cycle (`ControlRules.settle`), comme sa courbe ; faute de
    relevé lisible dans le cycle, elle reste la borne, un majorant."""
    if system.progress_status != PROGRESS_CLAMPED or system.cycle != cycle or system.observed_at is None:
        return
    # les relevés d'avant passent déjà jugés : un recalculé repasse lu, un borné sans ancre ne sert pas d'ancre
    readings: list[tuple[str | None, float | None, float | None, float | None]] = [
        (obs.state, obs.progress if obs.status in PROGRESS_KNOWN else None, obs.reinforcement, obs.undermining)
        for obs in series
        if obs.at < system.observed_at
    ]
    readings.append((system.state, system.progress, system.reinforcement, system.undermining))
    value, status = control.settle(readings)[-1]
    if status == PROGRESS_RECOMPUTED:
        system.progress, system.progress_status = value, status


# Last observation of a cycle: power, reinforcement, real undermining and tick erosion.
Past = tuple[str | None, float | None, float | None, float | None]
PastCycles = Mapping[int, Mapping[int, Past]]


class PastCycleHistory:
    """Keep one completed dashboard history for this engine, bound to its SQLite and rule inputs."""

    max_bytes = 64 * 1024 * 1024

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: tuple | None = None
        self._past: PastCycles | None = None

    def read(self, conn: sqlite3.Connection, cycle: int, control: ControlRules) -> PastCycles:
        path = getattr(getattr(conn, "_lease", None), "path", None)
        if path is None or not conn.in_transaction or not _table_exists(conn, "pp_cycle_revisions"):
            return _load_past(conn, cycle, control)
        rows = conn.execute(
            "SELECT cycle_id,token FROM pp_cycle_revisions WHERE cycle_id BETWEEN ? AND ? ORDER BY cycle_id LIMIT ?",
            (cycle - PAST_CYCLES, cycle - 1, PAST_CYCLES + 1),
        ).fetchall()
        revisions = dict(rows)
        if any(type(period) is not int or type(token) is not bytes or len(token) != 16 for period, token in rows):
            return _load_past(conn, cycle, control)
        periods = range(cycle - PAST_CYCLES, cycle)
        for period in periods:
            if (
                period not in revisions
                and conn.execute("SELECT 1 FROM pp_observations WHERE cycle_id=? LIMIT 1", (period,)).fetchone()
            ):
                return _load_past(conn, cycle, control)
        tokens = tuple(revisions.get(period) for period in periods)
        try:
            source = path.stat()
        except OSError:
            return _load_past(conn, cycle, control)
        values = (getattr(control, item.name) for item in fields(control))
        rules = tuple(tuple(sorted(v.items())) if isinstance(v, Mapping) else v for v in values)
        key = (path, source.st_dev, source.st_ino, cycle, tokens, type(control), rules)
        with self._lock:
            known = self._key == key
            cached = self._past
        if known and cached is not None:
            return cached
        past = _load_past(conn, cycle, control)
        if known:  # This revision previously exceeded the memory budget.
            return past
        frozen = {}
        size = sys.getsizeof(past) + sys.getsizeof(MappingProxyType(past))
        for address, periods in past.items():
            view = MappingProxyType(periods)
            size += sys.getsizeof(address) + sys.getsizeof(periods) + sys.getsizeof(view)
            for period, values in periods.items():
                size += sys.getsizeof(period) + sys.getsizeof(values) + sum(map(sys.getsizeof, values))
            if size > self.max_bytes:
                break
            frozen[address] = view
        retained = MappingProxyType(frozen) if size <= self.max_bytes else None
        with self._lock:
            self._key, self._past = key, retained
        return retained if retained is not None else past


def _load_past(
    conn: sqlite3.Connection, cycle: int, control: ControlRules, address: int | None = None
) -> dict[int, dict[int, Past]]:
    """Dernier relevé de chaque système pour les cycles précédents : (puissance, renforcement, déstabilisation réelle,
    érosion du tick) par cycle. L'érosion se lit sur ce relevé (progression enroulée décodée), comme au cycle courant,
    et n'est pas comptée comme une déstabilisation ; quand sa progression ne se lit pas (absente, illisible, écrite au
    plus bas que le jeu écrive), sur le dernier relevé du cycle dont la progression se lit, recalculée depuis les
    compteurs au besoin (`tracking.erosion_of`, la même règle que la fiche) : l'érosion est constante sur le cycle.

    Les colonnes nues d'un `GROUP BY` avec `MAX()` viennent de la ligne du maximum (règle de SQLite) : une passe,
    là où la jointure sur une sous-requête groupée prenait plus de deux minutes sur une base réelle ; les rares
    systèmes-cycles dont ce relevé ne se lit pas relisent leur cycle."""
    past: dict[int, dict[int, Past]] = defaultdict(dict)
    query = (
        "SELECT system_address, cycle_id, controlling_power, reinforcement, undermining, powerplay_state,"
        " control_progress, MAX(observed_at)"
        " FROM pp_observations WHERE cycle_id BETWEEN ? AND ?"
    )
    params = (cycle - PAST_CYCLES, cycle - 1)
    if address is not None:
        query += " AND system_address = ?"
        params += (address,)
    rows = conn.execute(query + " GROUP BY system_address, cycle_id", params).fetchall()
    for row in rows:
        reinforcement, undermining = row[3], row[4]
        progress, status = control.progress_status(row[5], row[6])
        if undermining is None:
            erosion = None
        elif reinforcement is not None and (
            status in (PROGRESS_READ, PROGRESS_DECODED) or control.band(row[5]) is None
        ):
            erosion = control.tick_erosion_cp(row[5], progress, reinforcement, undermining)
        else:
            erosion = _past_erosion(conn, control, int(row[0]), int(row[1]))
        past[int(row[0])][int(row[1])] = (
            canonical_power(row[2]),
            reinforcement,
            tracking.real_undermining(undermining, erosion),
            erosion,
        )
    return past


def _past_erosion(conn: sqlite3.Connection, control: ControlRules, address: int, cycle: int) -> float | None:
    """L'érosion d'un cycle passé dont le dernier relevé ne dit pas la progression : lue sur tous ses relevés."""
    rows = conn.execute(
        "SELECT powerplay_state, control_progress, reinforcement, undermining FROM pp_observations"
        " WHERE system_address = ? AND cycle_id = ? ORDER BY observed_at",
        (address, cycle),
    ).fetchall()
    judged = control.settle([(row[0], row[1], row[2], row[3]) for row in rows])
    return tracking.erosion_of(control, [(row[0], row[2], row[3]) for row in rows], judged)


def _cell(point: tuple[float, float, float], size: float) -> tuple[int, int, int]:
    return (math.floor(point[0] / size), math.floor(point[1] / size), math.floor(point[2] / size))


class Support:
    """Soutiens des Exploités : un Consolidé à 20 al, un Défendu à 30 al de la même puissance (portées de
    `[powerplay.mining.acquisition_range_ly]`, qui désignent aussi les soutiens). Un Exploité sans soutien à la fin
    du cycle redevient inoccupé : un Consolidé qui tombe entraîne ceux qu'il est seul à soutenir."""

    def __init__(self, systems: Mapping[int, PPSystem], ranges: Mapping[str, float]) -> None:
        self.ranges = {state: float(value) for state, value in ranges.items()}
        self.size = max(self.ranges.values(), default=30.0)
        self.grid: dict[tuple[str, tuple[int, int, int]], list[tuple[int, tuple[float, float, float], str]]] = (
            defaultdict(list)
        )
        for system in systems.values():
            if system.power and system.position and system.state in self.ranges:
                key = (system.power, _cell(system.position, self.size))
                self.grid[key].append((system.address, system.position, system.state))
        self._neighborhoods: dict[
            tuple[str, tuple[int, int, int]], list[tuple[int, tuple[float, float, float], str]]
        ] = {}
        self.supporters: dict[int, list[tuple[int, float]]] = {}
        self.sole: dict[int, list[tuple[int, float]]] = defaultdict(list)
        for system in systems.values():
            if system.state != "Exploited" or not system.power or not system.position:
                continue
            found = self.near(system.position, system.power)
            self.supporters[system.address] = found
            if len(found) == 1:
                self.sole[found[0][0]].append((system.address, found[0][1]))

    def near(self, point: tuple[float, float, float], power: str) -> list[tuple[int, float]]:
        """Consolidés et Défendus de `power` dont la portée atteint `point`, avec leur distance."""
        cell = _cell(point, self.size)
        key = power, cell
        neighbors = self._neighborhoods.get(key)
        if neighbors is None:
            cx, cy, cz = cell
            neighbors = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        neighbors.extend(self.grid.get((power, (cx + dx, cy + dy, cz + dz)), ()))
            self._neighborhoods[key] = neighbors
        found = []
        for address, other, state in neighbors:
            distance = math.dist(point, other)
            if distance <= self.ranges[state]:
                found.append((address, distance))
        return sorted(found, key=lambda item: item[1])

    def lost_with(self, system: PPSystem) -> list[tuple[int, float]]:
        """Exploités qui perdraient tout soutien si ce système descendait d'un cran : tous ceux qu'un Consolidé
        soutient seul ; pour un Défendu devenu Consolidé, ceux qui sont au-delà de la portée d'un Consolidé."""
        sole = self.sole.get(system.address, [])
        if system.state == "Stronghold":
            reach = self.ranges.get("Fortified", 0.0)
            return [item for item in sole if item[1] > reach]
        return list(sole) if system.state == "Fortified" else []


@dataclass(slots=True)
class _Context:
    conn: sqlite3.Connection
    rules: GameRules
    prefs: Prefs
    now: datetime
    cycle: int
    cycle_start: datetime
    tick: datetime
    systems: dict[int, PPSystem]
    series: dict[int, list[Obs]]
    past: PastCycles
    support: Support
    carriers: set[int]
    names: dict[int, str]
    # la faction suivie possède-t-elle les ports orbitaux connus du système ? lu à la demande (holo-écrans, décision 6)
    ports: dict[int, bool] = field(default_factory=dict)
    # ce qui majore tes mérites sans majorer les points (escadron, cible du jour relevée), lu à la demande
    boosts: contribution.Boosts | None = None
    scope_address: int | None = None

    def merit_rate(self, system: PPSystem, kind: str, *, emergency: bool = False) -> float:
        """Les mérites que tu gagnes pour un point de `kind` dans ce système, aujourd'hui : le taux des règles
        (`GameRules.merits_per_cp`), majoré de ce qui majore tes mérites sans majorer les points — ton escadron depuis
        ton entrée, la cible du jour relevée pour aujourd'hui (`contribution.Boosts`). L'effort d'une carte en mérites
        se dit à ce taux, celui auquel la fiche et le Bilan reconvertissent tes mérites en points."""
        if self.boosts is None:
            self.boosts = contribution.Boosts.load(self.conn, self.rules)
        squadron, focus = self.boosts.of(
            self.rules,
            power=self.prefs.power,
            kind=kind,
            moment=iso_utc(self.now),
            address=system.address,
            faction=system.faction,
        )
        return self.rules.merits_per_cp(kind, emergency=emergency, squadron=squadron, focus=focus)

    @property
    def hours_to_tick(self) -> float:
        return max(0.0, (self.tick - self.now).total_seconds() / 3600.0)

    def distance(self, position: tuple[float, float, float] | None) -> float | None:
        if position is None or self.prefs.reference is None:
            return None
        return math.dist(position, self.prefs.reference)

    def in_reach(self, position: tuple[float, float, float] | None, address: int) -> bool:
        """Dans ton rayon d'action (ou ciblé) ; sans rayon ni position connue, oui."""
        if address in self.prefs.target_systems or self.prefs.radius_ly is None:
            return True
        distance = self.distance(position)
        return distance is None or distance <= self.prefs.radius_ly


_local_observations: ContextVar[_Context | None] = ContextVar("local_strategy_observations", default=None)


@contextmanager
def shared_observations(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    now: datetime,
    history: PastCycleHistory | None = None,
    *,
    address: int | None = None,
) -> Iterator[None]:
    """Reuse observations for a dashboard and its details on the same open reader snapshot."""
    if not conn.in_transaction:
        yield
        return
    token = _local_observations.set(_context(conn, rules, prefs, now, address, history))
    try:
        yield
    finally:
        _local_observations.reset(token)


def _observations(
    conn: sqlite3.Connection, rules: GameRules, prefs: Prefs, now: datetime, address: int | None = None
) -> _Context:
    captured = _local_observations.get()
    if (
        captured is not None
        and captured.conn is conn
        and captured.rules is rules
        and captured.prefs is prefs
        and captured.now == now
        and (captured.scope_address is None or captured.scope_address == address)
    ):
        return captured
    return _context(conn, rules, prefs, now, address)


def _context(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    now: datetime,
    address: int | None = None,
    history: PastCycleHistory | None = None,
) -> _Context:
    cycle = cycle_id(now)
    ranges = rules.mining_rules.acquisition_range_ly
    systems = _load_systems(conn, prefs.power, rules.control, ranges, address)
    series = _load_series(conn, cycle, rules.control, address)
    for system in systems.values():
        _settle_system(system, series.get(system.address, []), rules.control, cycle)
    carriers = {
        int(row[0])
        for row in conn.execute(
            "SELECT DISTINCT system_address FROM stations WHERE is_stronghold_carrier = 1 AND last_seen_at >= ?",
            (iso_utc(now - timedelta(days=CARRIER_MEMORY_DAYS)),),
        )
        if row[0] is not None
    }
    return _Context(
        conn=conn,
        rules=rules,
        prefs=prefs,
        now=now,
        cycle=cycle,
        cycle_start=cycle_start(cycle),
        tick=cycle_start(cycle + 1),
        systems=systems,
        series=series,
        past=(
            history.read(conn, cycle, rules.control)
            if history is not None and address is None
            else _load_past(conn, cycle, rules.control, address)
        ),
        support=Support(systems, ranges),
        carriers=carriers,
        names={address: system.name for address, system in systems.items()},
        scope_address=address,
    )


def _value_at(series: Sequence[Obs], moment: datetime, start: datetime, gap: timedelta) -> tuple[float, float, bool]:
    """(déstabilisation, renforcement, estimé) cumulés au moment donné du cycle : 0 au tick ; sinon le dernier relevé
    d'avant, ou, faute de relevé, une interpolation entre le tick et le premier relevé (`tracking.counter_at`, la même
    règle que ta part ; `gap` : l'écart d'échantillonnage des règles). La série porte la déstabilisation réelle :
    l'érosion, inscrite d'un bloc au tick, ne s'étale pas sur les heures qui suivent."""
    undermining, estimated = tracking.counter_at(series, moment, start, lambda obs: obs.undermining, gap=gap)
    reinforcement, estimated_r = tracking.counter_at(series, moment, start, lambda obs: obs.reinforcement, gap=gap)
    return undermining, reinforcement, estimated or estimated_r


def reading(ctx: _Context, system: PPSystem) -> Reading | None:
    """Marge, déstabilisation réelle et renforcement de la fenêtre, rythme net et projection au tick ; None sans relevé
    exploitable.

    La fenêtre, ce sont les `window_hours` heures qui finissent au dernier relevé (depuis le tick au plus) :
    déstabilisation, renforcement et rythme ne changent qu'avec un relevé nouveau ; seules l'heure d'épuisement de la
    marge et l'âge du relevé avancent avec l'heure.

    L'érosion du tick se lit sur le relevé (`ControlRules.tick_erosion_cp`) et se retire du compteur de chaque relevé
    du cycle avant tout calcul : le rythme, la fenêtre et la projection ne portent que sur la déstabilisation réelle.
    Une progression enroulée sous le plancher se juge décodée ; écrite au plus bas que le jeu écrive, recalculée depuis
    les compteurs du cycle (`_settle_system`), sinon jugée comme un majorant (`bound`) ; illisible, le système n'est pas
    jugé."""
    control = ctx.rules.control
    band = control.band(system.state)
    # jugée au chargement (`_pp_system`, `_settle_system`) ; décodée de nouveau, sans effet sur une progression jugée
    progress = control.decode_progress(system.state, system.progress)
    if band is None or progress is None or system.observed_at is None:
        return None
    age = max(0.0, (ctx.now - system.observed_at).total_seconds() / 3600.0)
    margin = progress * band
    erosion = _erosion(ctx, system)
    real = tracking.real_undermining(system.undermining, erosion)
    result = Reading(
        band=band,
        margin=margin,
        current=system.cycle == ctx.cycle,
        age_hours=age,
        incomplete=system.undermining is None or system.reinforcement is None,
        counter=system.undermining,
        undermining=real,
        erosion=erosion,
        projected=margin,
        bound=system.progress_status == PROGRESS_CLAMPED,
    )
    if not result.current:
        return result
    result.hours_left = max(0.0, (ctx.tick - system.observed_at).total_seconds() / 3600.0)
    if not result.can_compare:
        return result
    # A window compares two pairs. Never splice counters from different readings.
    series = [
        Obs(obs.at, obs.reinforcement, max(0.0, obs.undermining - erosion), obs.progress)
        for obs in ctx.series.get(system.address, [])
        if obs.at <= system.observed_at and obs.reinforcement is not None and obs.undermining is not None
    ]
    if not series or series[-1].at < system.observed_at:
        series.append(Obs(system.observed_at, system.reinforcement, real, system.progress))
    # Anchor the window to its most recent reading, bounded by the tick. Idle time cannot shorten its coverage.
    start = max(system.observed_at - timedelta(hours=ctx.prefs.window_hours), ctx.cycle_start)
    undermining0, reinforcement0, estimated = _value_at(series, start, ctx.cycle_start, control.sample_gap)
    covered = (system.observed_at - start).total_seconds() / 3600.0
    if covered > 0.25:
        result.window_undermining = max(0.0, real - undermining0)
        result.window_reinforcement = max(0.0, system.reinforcement - reinforcement0)
        result.window_covered = covered
        result.window_estimated = estimated
    cycle_hours = (system.observed_at - ctx.cycle_start).total_seconds() / 3600.0
    if result.window_covered is not None and result.window_covered >= 1.0:
        net = (result.window_undermining or 0.0) - (result.window_reinforcement or 0.0)
        result.pace = net / result.window_covered
        # une fenêtre qui remonte jusqu'au tick donne la moyenne du cycle, et le dit : « au rythme du cycle »
        result.pace_source = "cycle" if start <= ctx.cycle_start else f"{ctx.prefs.window_hours} h"
    elif cycle_hours >= 1.0:
        result.pace = (real - system.reinforcement) / cycle_hours
        result.pace_source = "cycle"
    result.projected = margin - (result.pace or 0.0) * result.hours_left
    if margin <= 0:
        result.until_floor = 0.0
    elif result.pace is not None and result.pace > 0:
        result.until_floor = margin / result.pace
    return result


def _erosion(ctx: _Context, system: PPSystem) -> float | None:
    """L'érosion du tick du cycle d'un système : lue sur son dernier état quand sa progression se lit, sinon sur le
    dernier relevé du cycle dont la progression se lit (`tracking.erosion_of`, comme la fiche et les cycles passés)."""
    control = ctx.rules.control
    if system.reinforcement is not None and system.undermining is not None and system.progress_status in PROGRESS_KNOWN:
        return control.tick_erosion_cp(system.state, system.progress, system.reinforcement, system.undermining)
    if system.cycle != ctx.cycle or system.observed_at is None:
        return None
    moment = system.observed_at
    same = [obs for obs in ctx.series.get(system.address, []) if obs.at <= moment]
    same.append(
        Obs(moment, system.reinforcement, system.undermining, system.progress, system.progress_status, system.state)
    )
    return tracking.erosion_of(
        control,
        [(obs.state, obs.reinforcement, obs.undermining) for obs in same],
        [(obs.progress, obs.status) for obs in same],
    )


def _deficits(ctx: _Context, system: PPSystem) -> tuple[int, int, float]:
    """(cycles perdus, cycles relevés, déficit cumulé en CP) sur les derniers cycles sous la même puissance : un cycle
    est perdu quand la déstabilisation réelle y dépasse le renforcement (l'érosion du tick n'est pas une
    déstabilisation)."""
    lost = seen = 0
    net = 0.0
    for power, reinforcement, undermining, _erosion in ctx.past.get(system.address, {}).values():
        if power != system.power or reinforcement is None or undermining is None:
            continue
        seen += 1
        net += undermining - reinforcement
        if undermining > reinforcement:
            lost += 1
    return lost, seen, net


def _weakened(ctx: _Context, system: PPSystem, band: float) -> tuple[int, int] | None:
    """(cycles perdus, cycles relevés) si le système perd du terrain d'un cycle à l'autre : au moins deux cycles
    perdus et un déficit cumulé d'au moins `deficit_share` de la bande ; sinon None."""
    lost, seen, net = _deficits(ctx, system)
    if lost >= 2 and net >= ctx.rules.strategy.deficit_share * band:
        return lost, seen
    return None


def _ethos_keys(rules: GameRules, power: str, kind: str, target: str | None = None) -> list[str]:
    """Activités favorisées par ta puissance pour ce type de cible (+50 % de mérites et de CP), par clé."""
    return [
        activity.key
        for activity in rules.activities_for(kind, target)
        if power in rules.ethos_powers.get(activity.key, {}).get(kind, ())
    ]


def _labels(rules: GameRules, keys: Iterable[str], avoided: Iterable[str] = ()) -> list[Any]:
    """Les noms des activités, sans celles que la règle de la faction suivie écarte ici."""
    skip = set(avoided)
    return [_activity_name(key) for key in keys if key not in skip]


def _activity_name(key: str | None) -> Any:
    """Le nom d'une activité dans une carte : son terme, rendu dans ceux de qui la montre ; une clé inconnue reste."""
    return Term("activity", key) if terms.canonical("activity", key) else str(key or "?")


def _ethos(
    rules: GameRules, power: str, kind: str, target: str | None = None, avoided: Iterable[str] = ()
) -> list[Any]:
    """Activités favorisées par ta puissance pour ce type de cible (+50 % de mérites et de CP), sans les écartées."""
    return _labels(rules, _ethos_keys(rules, power, kind, target), avoided)


def _vulnerable_to(rules: GameRules, target: str | None, avoided: Iterable[str] = ()) -> list[Any]:
    return _labels(rules, rules.vulnerabilities.get(str(target or ""), ()), avoided)


def card_warnings(card: Mapping[str, Any], lang: Lang = FRENCH, code: str | None = None) -> list[str]:
    """Les avertissements d'une carte, à montrer en entier, dans une langue : celui de la juridiction se refait (la
    puissance et sa faction) ; `code`, le client des termes (celui de `lang` par défaut)."""
    if card.get("jurisdiction"):
        return [say(jurisdiction_msg(str(card["jurisdiction"]), card.get("power")), lang, code)]
    return [say(text, lang, code) for text in card.get("warnings") or []]


@dataclass(frozen=True, slots=True)
class Jurisdiction:
    """La règle de la faction suivie dans un système (décision 6) : ce qu'elle fait de chaque activité touchée, et la
    faction qui fait la loi quand une activité gardée y est un crime qu'elle enregistre (l'avertissement)."""

    conduct: dict[str, str] = field(default_factory=dict)
    faction: str | None = None

    @property
    def avoided(self) -> list[str]:
        return [key for key, value in self.conduct.items() if value == "avoid"]


def _ports_followed(ctx: _Context, address: int, faction: str) -> bool:
    if address not in ctx.ports:
        rows = ctx.conn.execute(
            "SELECT station_type, is_carrier, controlling_faction FROM stations WHERE system_address = ?", (address,)
        ).fetchall()
        ctx.ports[address] = ports_followed(rows, faction)
    return ctx.ports[address]


def jurisdiction(ctx: _Context, system: PPSystem, faction: str | None, effect: str) -> Jurisdiction:
    """La règle de la faction suivie pour une carte de déstabilisation ou d'acquisition : rien sans faction suivie ;
    sinon, d'après le fichier de règles, les activités écartées ici et l'avertissement quand elle contrôle le
    système."""
    if not faction:
        return Jurisdiction()
    held = same_faction(system.faction, faction)
    port = any(a.followed_faction_owner == "port" and a.is_crime(effect) for a in ctx.rules.activities.values()) and (
        _ports_followed(ctx, system.address, faction)
    )
    conduct = ctx.rules.followed_conduct(effect, system=held, port=port)
    warned = any(
        value == "warn" and ctx.rules.activities[key].pays(effect, system.power) for key, value in conduct.items()
    )
    return Jurisdiction(conduct=conduct, faction=faction if warned else None)


AVOIDED_WORDS = N_("{0} : écartée ici, {1}")
KEPT_WORDS = N_("{0} : {1}")
SOURCES_WORDS = N_("Sources : {0}")


def _avoided_reasons(rules: GameRules, rule: Jurisdiction, faction: str, cited: Iterable[str]) -> list[Reason]:
    """List warnings for activities the card would otherwise suggest. Each warning uses the exclusion reason from
    the rules.
    """
    out = []
    for key in dict.fromkeys(cited):
        activity = rules.activities.get(key)
        if activity is not None and rule.conduct.get(key) == "avoid":
            reason = Rule(activity.followed_faction_reason, faction)
            out.append(Reason("avoided", Sentence(Msg(AVOIDED_WORDS, _activity_name(key), reason))))
    return out


def _first_upper(text: str) -> str:
    """« carrier forteresse … » -> « Carrier forteresse … » : une phrase de la fiche devient une raison de carte."""
    return text[:1].upper() + text[1:]


def _sentence(text: str) -> str:
    """End a sentence with one full stop, including when it ends with an abbreviated name."""
    return text if text.endswith(".") else text + "."


def jurisdiction_help(rules: GameRules, rule: Jurisdiction, faction: str, effect: str, power: str | None) -> Join:
    """L'explication de l'avertissement, pour la fiche et l'infobulle, tirée du fichier de règles : ce que vaut chaque
    activité gardée ou écartée chez la faction suivie, puis ses sources."""
    parts: list[Any] = []
    sources: list[str] = []
    # ce que dit l'avertissement d'abord, puis ce qui est écarté, dans l'ordre du catalogue
    for key, value in sorted(rule.conduct.items(), key=lambda item: item[1] != "warn"):
        activity = rules.activities.get(key)
        if activity is None or (value == "warn" and not activity.pays(effect, power)):
            continue
        reason = Rule(activity.followed_faction_reason, faction)
        parts.append(Sentence(Msg(KEPT_WORDS if value == "warn" else AVOIDED_WORDS, _activity_name(key), reason)))
        if activity.followed_faction_source and activity.followed_faction_source not in sources:
            sources.append(activity.followed_faction_source)
    pieces: list[Any] = [Join(parts, " ")]
    if sources:
        pieces.append(Msg(SOURCES_WORDS, Sentence(Join([Rule(source) for source in sources], SEMICOLON))))
    if rules.followed_faction_note:
        pieces.append(Sentence(Rule(rules.followed_faction_note)))
    return Join(pieces, " ")


def _apply_jurisdiction(
    card: Card, rules: GameRules, rule: Jurisdiction, faction: str | None, effect: str, power: str | None
) -> None:
    """Porte la règle de la faction suivie sur la carte : l'avertissement quand elle fait la loi, les écartées."""
    card.avoided = rule.avoided
    if faction and rule.conduct:
        card.jurisdiction_help = jurisdiction_help(rules, rule, faction, effect, power)
    if rule.faction:
        card.jurisdiction = rule.faction
        card.warnings = [jurisdiction_msg(rule.faction, power)]


def _names_of(ctx: _Context, items: Iterable[tuple[int, float]], limit: int = 3) -> Names:
    return Names([ctx.names.get(address, str(address)) for address, _distance in items], limit)


ESTIMATED_START_WORDS = N_("{0} (début estimé)")
UNTIL_READING_WORDS = N_("{0} (jusqu'au relevé d'{1})")
RECENT_LABEL = N_("Déstabilisation récente")
INCOMPLETE_WORDS = N_("relevé incomplet")
NO_BASIS_WORDS = N_("aucune référence pour l'érosion")
RECENT_UNMEASURED_WORDS = N_("non mesurée : relevé juste après le tick ({0})")
RECENT_NOTHING_WORDS = N_("rien en {0}")
RECENT_WORDS = N_("{0} pts en {1}, renforcement {2}")
MARGIN_LABEL = N_("Marge")
MARGIN_WORDS = N_("{0} pts ({1} de la bande)")
CYCLE_LABEL = N_("Cycle")
CYCLE_WORDS = N_("renforcement {0}, déstabilisation réelle {1}")
CYCLE_EROSION_WORDS = N_("renforcement {0}, déstabilisation réelle {1}, érosion du tick {2}")


def _window_text(ctx: _Context, value: Reading) -> Any:
    """Durée réellement couverte par la fenêtre : les heures qui finissent au dernier relevé, depuis le tick au plus."""
    covered = value.window_covered or 0.0
    label: Any = Msg(HOURS, ctx.prefs.window_hours) if covered >= ctx.prefs.window_hours - 0.5 else Dur(covered)
    return Msg(ESTIMATED_START_WORDS, label) if value.window_estimated else label


def _window_metric(ctx: _Context, value: Reading) -> Metric:
    """La déstabilisation réelle de la fenêtre ; « non mesurée » quand le relevé suit de trop près le tick, jamais
    « rien ». La fenêtre finit au dernier relevé : sur un relevé vieux (`stale_hours`), elle le dit (« jusqu'au relevé
    d'il y a 2 j »), la déstabilisation d'ici là n'est pas relevée."""
    label = Msg(RECENT_LABEL)
    if not value.can_compare:
        return Metric("recent", label, Msg(INCOMPLETE_WORDS if value.incomplete else NO_BASIS_WORDS))
    if value.window_undermining is None:
        return Metric("recent", label, Msg(RECENT_UNMEASURED_WORDS, Ago(value.age_hours)))
    if not value.window_undermining and not value.window_reinforcement:
        text = Msg(RECENT_NOTHING_WORDS, _window_text(ctx, value))
    else:
        text = Msg(
            RECENT_WORDS, Num(value.window_undermining), _window_text(ctx, value), Num(value.window_reinforcement)
        )
    if value.age_hours > ctx.rules.strategy.stale_hours:
        text = Msg(UNTIL_READING_WORDS, text, Ago(value.age_hours))
    return Metric("recent", label, text)


def _most(value: Reading | Mapping[str, Any], number: Any) -> Bound:
    """« au plus » devant une marge ou une projection qui sont des majorants : la progression est écrite au plus bas
    que le jeu écrive, sans relevé du cycle pour la recalculer (`Reading.bound`) ; la vraie est au plus celle-là."""
    bound = value.get("bound") if isinstance(value, Mapping) else value.bound
    return Bound(number, "most", bool(bound))


def _least(value: Reading, number: Any) -> Bound:
    """« au moins » devant un effort tiré d'un majorant : la marge vraie est plus basse, l'effort plus grand."""
    return Bound(number, "least", value.bound)


def _margin_metric(system: PPSystem, value: Reading) -> Metric:
    """« Marge : −5 000 pts (−1,4 % de la bande) », « au plus » quand elle est un majorant (HR 2204, écrit à
    −100 % sans relevé du cycle pour le recalculer)."""
    text = Msg(MARGIN_WORDS, _most(value, Signed(value.margin)), _most(value, Pct(system.progress)))
    return Metric("margin", Msg(MARGIN_LABEL), text)


def _pp_raw(system: PPSystem, value: Reading) -> dict[str, float]:
    """Les valeurs nues des chiffres Powerplay d'une carte : marge et part de la bande, déstabilisation récente,
    compteurs du cycle, projection au tick."""
    raw = {"margin": float(value.margin)}
    if value.undermining is not None:
        raw["cycle"] = float(value.undermining)
    if system.progress is not None:
        raw["progress"] = float(system.progress)
    if value.window_undermining is not None:
        raw["recent"] = float(value.window_undermining)
    if value.pace is not None:
        raw["at_tick"] = float(value.projected)
    return raw


def _cycle_metric(system: PPSystem, value: Reading) -> Metric:
    """Les compteurs du cycle : renforcement, déstabilisation réelle, et l'érosion du tick à part quand il y en a."""
    if value.erosion is not None and value.erosion >= 0.5:
        text = Msg(CYCLE_EROSION_WORDS, Num(system.reinforcement), Num(value.undermining), Num(value.erosion))
    else:
        text = Msg(CYCLE_WORDS, Num(system.reinforcement), Num(value.undermining))
    return Metric("cycle", Msg(CYCLE_LABEL), text)


# --- Powerplay : ta puissance --------------------------------------------------------------------------------


NOT_READ_WORDS = N_("pas relevé depuis le tick : état inconnu")
NOT_READ_TARGET_WORDS = N_("{0} : aucun relevé de ce cycle, passe sur place ou attends un saut relayé par EDDN.")
# ce qui arrive à un système de ta puissance : les titres de sa carte, du plus grave au moins grave
BELOW_LOST_WORDS = N_("sous son plancher : perdu au tick")
BELOW_DOWN_WORDS = N_("sous son plancher : descend en {0} au tick")
FALLS_IN_WORDS = N_("tombe dans {0} au rythme {1}")
THIN_IN_WORDS = N_("attaqué : marge mince dans {0} au rythme {1}")
PROJECTED_WORDS = N_("chute projetée, non confirmée : relevé d'{0}")
WOULD_FALL_WORDS = N_("tomberait avant le tick si la déstabilisation continue (dans {0})")
THIN_IF_WORDS = N_("attaqué : marge mince au tick si la déstabilisation continue")
NO_SUPPORT_WORDS = N_("aucun soutien connu : {0} à 20 al ou {1} à 30 al")
FRESH_WORDS = N_("acquis cette semaine, marge minime")
THIN_WORDS = N_("marge mince au tick")
THIN_NOW_WORDS = N_("marge actuelle mince")
LOSING_WORDS = N_("perd du terrain : déstabilisé plus que renforcé {0} cycles sur {1}")
SOLE_WORDS = Nn_("soutient seul {0} Exploité(s)", "soutient seul {0} Exploité(s)")
HOLDS_WORDS = N_("tient : rien d'urgent")
# et ses raisons
VERIFY_WINDOW_WORDS = N_(
    "Déstabilisation réelle de {0} pts ce cycle, mais aucune fenêtre mesurée (relevé juste après le tick) : la chute au"
    " tick n'est qu'une projection au rythme {1}."
)
VERIFY_OLD_WORDS = N_(
    "Déstabilisation réelle de {0} pts ce cycle, mais relevé vieux de {1} : la chute au tick n'est qu'une projection au"
    " rythme {2}."
)
BELOW_REASONS = {
    (False, True): N_("Sous son plancher de {0} pts : sans renforcement, {1} redevient inoccupé au tick."),
    (False, False): N_("Sous son plancher de {0} pts : sans renforcement, {1} descend en {2} au tick."),
    (True, True): N_("Sous son plancher d'au moins {0} pts : sans renforcement, {1} redevient inoccupé au tick."),
    (True, False): N_("Sous son plancher d'au moins {0} pts : sans renforcement, {1} descend en {2} au tick."),
}
EMERGENCY_WORDS = N_("Emergency Defence : +35 % de mérites de renforcement tant qu'il est sous son plancher.")
WINDOW_WORDS = N_("Déstabilisation de {0} pts en {1}, contre {2} de renforcement.")
EXHAUSTED_WORDS = N_(
    "Au rythme {0}, la marge s'épuise dans {1}, avant le tick (dans {2}) ; un rythme mesuré sur quelques heures ne"
    " dure pas forcément."
)
EXHAUSTED_ALREADY_WORDS = N_(
    "Au rythme {0}, la marge serait déjà épuisée, avant le tick (dans {1}) ; un rythme mesuré sur quelques heures ne"
    " dure pas forcément."
)
SOLE_FALL_WORDS = Nn_(
    "Soutient seul {0} Exploité(s), qui tomberaient avec lui : {1}.",
    "Soutient seul {0} Exploité(s), qui tomberaient avec lui : {1}.",
)
# jamais d'article devant un terme du jeu : avec les termes du client anglais, « une Stronghold » (C2)
NO_SUPPORT_REASON = N_("Aucun soutien connu, ni {0} à 20 al ni {1} à 30 al : il redevient inoccupé au tick.")
FRESH_REASON = N_("Acquis cette semaine : aucune protection n'est documentée pour une acquisition neuve.")
LOSING_REASON = N_("Plus déstabilisé que renforcé {0} des {1} derniers cycles relevés.")
FACTION_HELD_REASON = N_(
    "Contrôlé par {0} : l'avantage de faction de l'escadron y vaut ; abattre les agents ennemis y est légal."
)
SOLE_NEAR_WORDS = Nn_(
    "Soutient seul {0} Exploité(s) à moins de 20 al.", "Soutient seul {0} Exploité(s) à moins de 20 al."
)
OLD_VERIFY_WORDS = N_("Relevé vieux de {0} : à confirmer sur place.")
# ses chiffres et ses consignes
AT_TICK_LABEL = N_("Au tick")
AT_TICK_WORDS = N_("{0} pts au rythme {1}")
REINFORCE_LABEL = N_("Renforcement utile")
NEED_WORDS = N_("{0} pts ≈ {1} mérites")
REINFORCE_ETHOS_WORDS = N_("Renforcer : {0} (éthos {1}, +50 %).")
REINFORCE_WORDS = N_("Renforcer.")
VERIFY_ACTION = N_(
    "Passe sur place ou attends un relevé EDDN : la déstabilisation est réelle, sa suite n'est pas mesurée."
)
FACTION_MERITS_ACTION = N_("Passe tes mérites par {0} : ses dons et missions de soutien, les ventes à ses stations.")
FLOOR_ACTION = N_("Il faut au moins {0} pts de renforcement net avant jeudi 07:00 UTC.")


def _defense_card(ctx: _Context, system: PPSystem, faction: str | None) -> Card | None:
    rules, prefs = ctx.rules, ctx.prefs
    pinned = system.address in prefs.target_systems
    if not prefs.power or rules.hq_power(system.name) == system.power:
        return None  # la capitale ne se renforce ni ne se sape
    value = reading(ctx, system)
    if value is None or not value.current:
        if not pinned:
            return None
        kind = target_kind(prefs, system.address) or "perso"
        return Card(
            key=f"pp:{system.address}",
            section="defend_later",
            address=system.address,
            name=system.name,
            severity="info",
            priority=0.0,
            headline=Msg(NOT_READ_WORDS),
            badges=[_state(system.state), system.power or "?"],
            # la consigne de la cible d'escadron part avec sa carte ; celle d'une cible perso, jamais
            reasons=[
                Reason(
                    "perso_target" if kind == "perso" else "other",
                    Msg(NOT_READ_TARGET_WORDS, Msg(TARGET_LABELS[kind])),
                )
            ],
            distance_ly=ctx.distance(system.position),
            observed_at=iso_utc(system.observed_at) if system.observed_at else None,
            age_hours=value.age_hours if value else None,
            pinned=True,
            power=system.power,
            state=system.state,
        )
    stale = value.age_hours > rules.strategy.stale_hours
    # sape réelle mesurée dans la fenêtre, sur un relevé frais : la seule qui fasse une menace « À défendre ». Un relevé
    # de plus de `stale_hours` n'y entre jamais, même quand une fenêtre de 72 h le contient (décision 5)
    attacked = (
        not stale and value.window_undermining is not None and value.window_undermining >= rules.strategy.attack_min_cp
    )
    # réellement sapé ce cycle, mais sans mesure récente : une chute projetée reste « À vérifier sur place »
    undermined = value.undermining is not None and value.undermining >= rules.strategy.attack_min_cp
    unconfirmed = stale or value.window_undermining is None
    fragile_band = rules.strategy.fragile_progress * value.band
    horizon = min(value.hours_left, rules.strategy.projection_horizon_hours)
    lost = ctx.support.lost_with(system)
    supporters = ctx.support.supporters.get(system.address)
    weakened = _weakened(ctx, system, value.band)
    fresh = (
        system.state == "Exploited"
        and system.state_since is not None
        and (ctx.now - system.state_since).days < rules.strategy.fresh_days
    )
    lower = _state(LOWER_STATE.get(system.state or ""))
    headline: Msg
    if value.margin < 0:
        severity, section = "critique", "defend_now"
        headline = Msg(BELOW_LOST_WORDS) if system.state == "Exploited" else Msg(BELOW_DOWN_WORDS, lower)
    elif attacked and value.until_floor is not None and value.until_floor <= horizon:
        severity, section = "critique", "defend_now"
        headline = Msg(FALLS_IN_WORDS, Dur(_until_floor_now(value)), _rhythm(value))
    elif attacked and value.margin - max(0.0, value.pace or 0.0) * horizon < fragile_band:
        severity, section = "élevée", "defend_now"
        headline = Msg(THIN_IN_WORDS, Dur(horizon), _rhythm(value))
    elif undermined and unconfirmed and value.pace is not None and value.projected < 0:
        severity, section = "moyenne", "verify_now"
        headline = Msg(PROJECTED_WORDS, Ago(value.age_hours))
    elif attacked and value.projected < 0:
        severity, section = "moyenne", "defend_later"
        headline = Msg(WOULD_FALL_WORDS, Dur(_until_floor_now(value)))
    elif attacked and value.projected < fragile_band:
        severity, section = "moyenne", "defend_later"
        headline = Msg(THIN_IF_WORDS)
    elif supporters is not None and not supporters:
        severity, section = "moyenne", "defend_later"
        headline = Msg(NO_SUPPORT_WORDS, _state("Fortified"), _state("Stronghold"))
    elif fresh and value.margin < fragile_band:
        severity, section = "moyenne", "defend_later"
        headline = Msg(FRESH_WORDS)
    elif value.projected < fragile_band:
        severity, section = "moyenne", "defend_later"
        headline = Msg(THIN_WORDS if value.pace is not None else THIN_NOW_WORDS)
    elif weakened is not None:
        severity, section = "moyenne", "defend_later"
        headline = Msg(LOSING_WORDS, weakened[0], weakened[1])
    elif lost and attacked and value.margin < rules.control.decay_floor * value.band:
        severity, section = "moyenne", "defend_later"
        headline = Plural(*SOLE_WORDS, len(lost), len(lost))
    elif pinned:
        severity, section = "info", "defend_later"
        headline = Msg(HOLDS_WORDS)
    else:
        return None
    reinforcement_rate = ctx.merit_rate(system, "reinforcement", emergency=value.margin < 0)
    need = max(0.0, -value.projected) if value.pace is not None else max(0.0, -value.margin)
    reasons: list[Reason] = []

    def say_why(text: Any) -> None:
        reasons.append(Reason("other", text))

    verify = section == "verify_now"
    if verify:
        if value.window_undermining is None and not stale:
            say_why(Msg(VERIFY_WINDOW_WORDS, Num(value.undermining), _rhythm(value)))
        else:
            say_why(Msg(VERIFY_OLD_WORDS, Num(value.undermining), Dur(value.age_hours), _rhythm(value)))
    if value.margin < 0:
        exploited = system.state == "Exploited"
        words = BELOW_REASONS[(value.bound, exploited)]
        say_why(Msg(words, Num(-value.margin), system.name, *(() if exploited else (lower,))))
        say_why(Msg(EMERGENCY_WORDS))
    if value.window_undermining is not None and value.window_undermining > 0:
        say_why(
            Msg(WINDOW_WORDS, Num(value.window_undermining), _window_text(ctx, value), Num(value.window_reinforcement))
        )
    if value.until_floor is not None and 0 < value.until_floor < value.hours_left:
        # les deux durées partent de maintenant : la marge s'épuise depuis l'heure du relevé, le tick se compte d'ici
        left = _until_floor_now(value)
        if left > 0:
            say_why(Msg(EXHAUSTED_WORDS, _rhythm(value), Dur(left), Dur(ctx.hours_to_tick)))
        else:
            say_why(Msg(EXHAUSTED_ALREADY_WORDS, _rhythm(value), Dur(ctx.hours_to_tick)))
    if lost:
        say_why(Plural(*SOLE_FALL_WORDS, len(lost), len(lost), _names_of(ctx, lost)))
    if supporters is not None and not supporters:
        say_why(Msg(NO_SUPPORT_REASON, _state("Fortified"), _state("Stronghold")))
    if fresh:
        say_why(Msg(FRESH_REASON))
    if weakened is not None:
        say_why(Msg(LOSING_REASON, weakened[0], weakened[1]))
    if faction and same_faction(system.faction, faction):
        # chez ta puissance, abattre un agent ennemi n'est pas un crime (décision 6) : rien d'écarté ni d'averti
        say_why(Msg(FACTION_HELD_REASON, faction))
    if ctx.support.sole.get(system.address) and not lost:
        count = len(ctx.support.sole[system.address])
        say_why(Plural(*SOLE_NEAR_WORDS, count, count))
    if pinned:
        reasons.append(_target_reason(prefs, system.address))
    if stale and not verify:
        # une raison qui avertit ; « À vérifier sur place » le dit déjà dans son constat
        reasons.append(Reason("stale", Msg(OLD_VERIFY_WORDS, Dur(value.age_hours))))
    metrics = [
        _margin_metric(system, value),
        _window_metric(ctx, value),
        _cycle_metric(system, value),
    ]
    if value.pace is not None:
        projected = Msg(AT_TICK_WORDS, _most(value, Signed(value.projected)), _rhythm(value))
        metrics.append(Metric("at_tick", Msg(AT_TICK_LABEL), projected))
    raw = _pp_raw(system, value)
    if need > 0:
        useful = Msg(NEED_WORDS, _least(value, Num(need)), Num(need * reinforcement_rate))
        metrics.append(Metric("reinforce", Msg(REINFORCE_LABEL), useful))
        raw["reinforce"] = float(need)
    ethos = _ethos(rules, prefs.power, "reinforcement")
    actions: list[Any] = [Msg(REINFORCE_ETHOS_WORDS, Join(ethos), Of(prefs.power)) if ethos else Msg(REINFORCE_WORDS)]
    if verify:
        actions.insert(0, Msg(VERIFY_ACTION))
    if faction and same_faction(system.faction, faction):
        actions.append(Msg(FACTION_MERITS_ACTION, faction))
    if value.margin < 0:
        actions.append(Msg(FLOOR_ACTION, Num(-value.margin)))
    weights = rules.strategy
    worth = weights.state_weights.get(system.state or "", 1.0) + weights.dependent_weight * len(lost)
    if faction and same_faction(system.faction, faction):
        worth *= weights.faction_weight
    if pinned:
        worth *= weights.target_weight
    priority = SEVERITY_WEIGHT[severity] * worth / (1.0 + need / weights.effort_scale_cp)
    if stale:
        priority *= 0.8
    return Card(
        key=f"pp:{system.address}",
        section=section,
        address=system.address,
        name=system.name,
        severity=severity,
        priority=round(priority, 4),
        headline=headline,
        badges=[_state(system.state), system.power or "?"]
        + ([faction] if faction and same_faction(system.faction, faction) else []),
        metrics=metrics,
        raw=raw,
        reasons=reasons,
        actions=actions,
        distance_ly=ctx.distance(system.position),
        observed_at=iso_utc(system.observed_at) if system.observed_at else None,
        age_hours=value.age_hours,
        pinned=pinned,
        power=system.power,
        state=system.state,
        need_cp=need or None,
        need_merits=need * reinforcement_rate or None,
        effort_activity="reinforcement",
        margin_cp=round(value.margin, 1),
    )


def _until_floor_now(value: Reading) -> float:
    """Heures d'ici à l'épuisement de la marge : `until_floor` part de l'heure du relevé, pas de maintenant."""
    return max(0.0, (value.until_floor or 0.0) - value.age_hours)


# d'où vient la projection : du cycle, ou des heures de la fenêtre, et dans quel sens
RHYTHM_WORDS = {
    ("cycle", True): N_("du cycle (déstabilisation nette {0} pts/h)"),
    ("cycle", False): N_("du cycle (renforcement net {0} pts/h)"),
    ("window", True): N_("des {1} (déstabilisation nette {0} pts/h)"),
    ("window", False): N_("des {1} (renforcement net {0} pts/h)"),
}
RHYTHM_UNKNOWN = N_("inconnu")


def _rhythm(value: Reading) -> Msg:
    """« des 24 h (déstabilisation nette 1 200 pts/h) » : d'où vient la projection."""
    if value.pace is None:
        return Msg(RHYTHM_UNKNOWN)
    source = "cycle" if value.pace_source == "cycle" else "window"
    return Msg(RHYTHM_WORDS[(source, value.pace > 0)], Num(abs(value.pace)), value.pace_source)


# --- Powerplay : puissances adverses ----------------------------------------------------------------------------


ALREADY_BELOW_WORDS = N_("déjà sous son plancher : tombe au tick si la défense ne suit pas")
FALLS_NOW_WORDS = N_("tombe dans {0} au rythme actuel : assurer la chute")
FALLS_FOR_WORDS = N_("tombe au tick pour ≈ {0} pts de déstabilisation nette")
CRUMBLES_WORDS = N_("s'effrite : tomberait avant le tick si la déstabilisation continue (dans {0})")
RETAKE_WORDS = N_("reprise possible après sa chute")
DEPENDENTS_WORDS = N_("{0} Exploités tomberaient avec lui")
BADLY_HELD_WORDS = N_("mal défendu : déstabilisé plus que renforcé {0} cycles sur {1}")
HOLDS_FOR_WORDS = N_("tient : ≈ {0} pts de déstabilisation nette pour le faire tomber")
FRESH_ENEMY_WORDS = N_("Acquis il y a {0} j : marge de {1} pts seulement.")
WINDOW_ENEMY_WORDS = N_("En {0} : déstabilisation {1} pts, renforcement {2}.")
IN_RANGE_RETAKE_WORDS = N_("À portée d'acquisition {0} : reprise possible au cycle suivant sa chute.")
IN_RANGE_NEIGHBOUR_WORDS = N_("À portée d'acquisition {0} : voisin direct.")
SOLE_ENEMY_WORDS = Nn_("Soutient seul {0} Exploité(s) {1} : {2}.", "Soutient seul {0} Exploité(s) {1} : {2}.")
LOST_MORE_WORDS = N_("{0} y a perdu plus qu'il n'a renforcé {1} des {2} derniers cycles.")
EXHAUSTS_WORDS = N_("Au rythme {0}, sa marge s'épuise dans {1}.")
VULNERABLE_WORDS = N_("{0} est vulnérable à : {1} (+50 % de mérites).")
TARGET_POWER_WORDS = N_("Puissance ciblée.")
OLD_DEFENCE_WORDS = N_("Relevé vieux de {0} : la défense a pu bouger depuis.")
UNDERMINE_LABEL = N_("À déstabiliser")
UNDERMINE_NEED_WORDS = N_("{0} pts nets ≈ {1} mérites")
UNDERMINE_ENOUGH_WORDS = N_("la déstabilisation en cours suffit")
UNDERMINE_ETHOS_WORDS = N_("Déstabiliser : {0} (éthos {1}, +50 %).")
UNDERMINE_WORDS = N_("Déstabiliser.")
VULNERABLE_ACTION = N_("Profite des vulnérabilités {0} : {1}.")
RETAKE_ACTION = N_("Après sa chute, acquérir au cycle suivant : {0} est à portée.")


def _attack_card(ctx: _Context, system: PPSystem, faction: str | None, in_range: bool) -> Card | None:
    rules, prefs = ctx.rules, ctx.prefs
    pinned = system.address in prefs.target_systems
    targeted = system.power in prefs.target_powers
    if not prefs.power or (prefs.target_powers and not targeted and not pinned):
        return None
    if system.state not in rules.hostile_states or rules.hq_power(system.name) == system.power:
        return None
    carrier = system.address in ctx.carriers
    if carrier and not pinned:
        return None  # un carrier forteresse annule presque toute la sape
    value = reading(ctx, system)
    if value is None or not value.current:
        return None
    stale = value.age_hours > rules.strategy.stale_hours
    weights = rules.strategy
    horizon = min(value.hours_left, weights.projection_horizon_hours)
    pace = value.pace or 0.0
    # sape nette à produire d'ici le tick : la marge, moins ce que les autres sapent déjà (compté sur l'horizon
    # seulement : une attaque vient par poussées), plus ce que le défenseur renforce jusqu'au tick
    to_drop = max(0.0, max(0.0, value.margin) + 1.0 - max(0.0, pace) * horizon + max(0.0, -pace) * value.hours_left)
    # Reaching the floor is not a fall. Without a measured loss rate the last point is still needed.
    falling = to_drop <= 1.0 and (value.margin < 0 or pace > 0)
    lost = ctx.support.lost_with(system)
    weakened = _weakened(ctx, system, value.band)
    front = in_range or len(lost) >= 2 or targeted or pinned
    headline: Msg
    if to_drop <= weights.attack_now_max_cp:
        section, severity = "attack_now", "opportunité"
        if value.margin < 0:
            headline = Msg(ALREADY_BELOW_WORDS)
        elif falling:
            headline = Msg(FALLS_NOW_WORDS, Dur(_until_floor_now(value)))
        else:
            headline = Msg(FALLS_FOR_WORDS, Num(to_drop))
    elif front and value.projected < 0:
        section, severity = "attack_later", "opportunité"
        headline = Msg(CRUMBLES_WORDS, Dur(_until_floor_now(value)))
    elif (system.state == "Exploited" and in_range and to_drop <= 5 * weights.attack_now_max_cp) or (
        len(lost) >= 2 and to_drop <= 5 * weights.attack_now_max_cp
    ):
        section, severity = "attack_later", "opportunité"
        headline = Msg(RETAKE_WORDS) if in_range else Msg(DEPENDENTS_WORDS, len(lost))
    elif front and weakened is not None and value.margin < rules.control.decay_floor * value.band:
        section, severity = "attack_later", "opportunité"
        headline = Msg(BADLY_HELD_WORDS, weakened[0], weakened[1])
    elif pinned:
        section, severity = "attack_later", "info"
        headline = Msg(HOLDS_FOR_WORDS, Num(to_drop))
    else:
        return None
    reasons: list[Reason] = []

    def say_why(text: Any) -> None:
        reasons.append(Reason("other", text))

    if system.state == "Exploited" and system.state_since and (ctx.now - system.state_since).days < weights.fresh_days:
        say_why(Msg(FRESH_ENEMY_WORDS, (ctx.now - system.state_since).days, Num(value.margin)))
    if value.window_undermining is not None and (value.window_undermining or value.window_reinforcement):
        say_why(
            Msg(
                WINDOW_ENEMY_WORDS,
                _window_text(ctx, value),
                Num(value.window_undermining),
                Num(value.window_reinforcement),
            )
        )
    if in_range:
        words = IN_RANGE_RETAKE_WORDS if system.state == "Exploited" else IN_RANGE_NEIGHBOUR_WORDS
        say_why(Msg(words, Of(prefs.power)))
    if lost:
        say_why(Plural(*SOLE_ENEMY_WORDS, len(lost), len(lost), Of(system.power), _names_of(ctx, lost)))
    if weakened is not None:
        say_why(Msg(LOST_MORE_WORDS, system.power, weakened[0], weakened[1]))
    if value.until_floor is not None and 0 < value.until_floor < value.hours_left:
        say_why(Msg(EXHAUSTS_WORDS, _rhythm(value), Dur(_until_floor_now(value))))
    # chez la faction suivie, la règle suit la victime (décision 6) : les crimes contre sa police ou ses vaisseaux, et
    # le piratage de ses ports, sortent de la consigne ; les agents de puissance restent, avec l'avertissement
    rule = jurisdiction(ctx, system, faction, "undermining")
    # un carrier forteresse annule la sape activité par activité (I3) : la consigne ne cite que ce qui paie encore
    cancelled = [key for key, a in rules.activities.items() if not a.works_with_stronghold_carrier] if carrier else []
    skipped = [*rule.avoided, *cancelled]
    vulnerable = _vulnerable_to(rules, system.power, skipped)
    if vulnerable:
        say_why(Msg(VULNERABLE_WORDS, system.power, Join(vulnerable)))
    if faction:
        cited = [
            *_ethos_keys(rules, prefs.power, "undermining", system.power),
            *rules.vulnerabilities.get(str(system.power or ""), ()),
        ]
        reasons.extend(_avoided_reasons(rules, rule, faction, cited))
    # le porte-vaisseaux de forteresse et le relevé ancien avertissent, à leur place dans la liste
    if carrier:
        reasons.append(Reason("carrier", Sentence(Cap(carrier_msg(rules, system.power)))))
    if targeted:
        say_why(Msg(TARGET_POWER_WORDS))
    if pinned:
        reasons.append(_target_reason(prefs, system.address))
    if stale:
        reasons.append(Reason("stale", Msg(OLD_DEFENCE_WORDS, Dur(value.age_hours))))
    metrics = [
        _margin_metric(system, value),
        _window_metric(ctx, value),
        _cycle_metric(system, value),
    ]
    raw = _pp_raw(system, value)
    need_cp = need_merits = None
    if value.can_compare or value.margin >= 0:
        merits = to_drop * ctx.merit_rate(system, "undermining")
        needed = Msg(UNDERMINE_ENOUGH_WORDS) if falling else Msg(UNDERMINE_NEED_WORDS, Num(to_drop), Num(merits))
        metrics.append(Metric("undermine", Msg(UNDERMINE_LABEL), needed))
        raw["undermine"] = to_drop
        if not falling:
            need_cp, need_merits = to_drop, merits
    ethos = _ethos(rules, prefs.power, "undermining", system.power, skipped)
    actions: list[Any] = [Msg(UNDERMINE_ETHOS_WORDS, Join(ethos), Of(prefs.power)) if ethos else Msg(UNDERMINE_WORDS)]
    if vulnerable:
        actions.append(Msg(VULNERABLE_ACTION, Of(system.power), Join(vulnerable)))
    if system.state == "Exploited" and in_range:
        actions.append(Msg(RETAKE_ACTION, prefs.power))
    worth = 1.0 + (1.0 if system.state == "Exploited" and in_range else 0.0) + weights.dependent_weight * len(lost)
    if targeted:
        worth *= weights.target_power_weight
    if pinned:
        worth *= weights.target_weight
    priority = SEVERITY_WEIGHT[severity] * worth / (1.0 + to_drop / weights.effort_scale_cp)
    if stale:
        priority *= 0.8
    card = Card(
        key=f"pp:{system.address}",
        section=section,
        address=system.address,
        name=system.name,
        severity=severity,
        priority=round(priority, 4),
        headline=headline,
        badges=[_state(system.state), system.power or "?"]
        + ([faction] if faction and same_faction(system.faction, faction) else []),
        metrics=metrics,
        raw=raw,
        reasons=reasons,
        actions=actions,
        distance_ly=ctx.distance(system.position),
        observed_at=iso_utc(system.observed_at) if system.observed_at else None,
        age_hours=value.age_hours,
        pinned=pinned,
        power=system.power,
        state=system.state,
        need_cp=need_cp,
        need_merits=need_merits,
        effort_activity="undermining",
    )
    _apply_jurisdiction(card, rules, rule, faction, "undermining", system.power)
    return card


ACQUIRED_WORDS = N_("acquis au tick si l'avance tient")
ACQUIRED_LEAD_WORDS = N_("acquis au tick si l'avance tient (+{0} pts)")
CLOSE_RACE_WORDS = N_("{0} suit à {1} pts : la course reste ouverte jusqu'au tick.")
LEADS_WORDS = N_("{0} mène : {1} pts pour repasser devant")
CROSSED_WORDS = N_("{0} a franchi le seuil d'acquisition ; au tick, le plus haut score l'emporte.")
TO_THRESHOLD_WORDS = N_("{0} pts pour atteindre le seuil d'acquisition")
CONFLICT_OPEN_WORDS = N_("Conflit d'acquisition ouvert avec {0} ({1} du seuil).")
CONFLICT_PASSED_WORDS = N_("{0} a passé le seuil de conflit ({1} du seuil).")
PROGRESS_WORDS = N_("Progression {0} : {1} du seuil de {2} pts.")
RACE_WORDS = N_("{0} ({1} pts)")
USEFUL_LABEL = N_("Utile")
ACQUISITION_ETHOS_WORDS = N_("Acquisition : {0} (éthos {1}, +50 %).")
ACQUISITION_WORDS = N_("Acquisition.")


def acquired(card: Card | Mapping[str, Any]) -> bool:
    """La carte d'acquisition dit-elle « acquis au tick si l'avance tient » ? Lu au gabarit, jamais au mot."""
    headline = card.get("headline") if isinstance(card, Mapping) else card.headline
    return isinstance(headline, Msg) and headline.template in (ACQUIRED_WORDS, ACQUIRED_LEAD_WORDS)


def race_share(metric: Metric | Sequence[Any]) -> float | None:
    """La part d'une puissance dans la course d'une acquisition (1,0 : le seuil), lue à l'argument de son chiffre
    (`RACE_WORDS`), jamais au mot affiché : la carte de la fenêtre regroupe les rivaux à 0 %. None
    pour un autre chiffre, ou un chiffre relu en texte."""
    key, _label, value = metric
    if key != "race" or not isinstance(value, Msg) or value.template != RACE_WORDS or not value.args:
        return None
    share = value.args[0]
    return float(share.value) if isinstance(share, Pct) and share.value is not None else None


def _acquisition_card(ctx: _Context, system: PPSystem, faction: str | None = None) -> Card | None:
    rules, prefs = ctx.rules, ctx.prefs
    mine = system.conflict.get(prefs.power)
    if not prefs.power or mine is None or system.power is not None:
        return None
    threshold = rules.control.acquisition_threshold
    others = sorted(((p, v) for p, v in system.conflict.items() if p != prefs.power), key=lambda item: -item[1])
    best_other = others[0] if others else None
    age = (ctx.now - system.observed_at).total_seconds() / 3600.0 if system.observed_at else None
    if system.cycle != ctx.cycle:
        return None
    pinned = system.address in prefs.target_systems
    close = rules.strategy.race_close_gap
    reasons: list[Reason] = []
    need = 0.0
    headline: Msg
    if mine >= 1.0 and (best_other is None or mine > best_other[1]):
        lead = mine - (best_other[1] if best_other else 0.0)
        severity = "élevée" if best_other and lead < close else "info"
        headline = Msg(ACQUIRED_LEAD_WORDS, Num(lead * threshold)) if best_other else Msg(ACQUIRED_WORDS)
        if best_other and lead < close:
            need = (close - lead) * threshold
            reasons.append(Reason("other", Msg(CLOSE_RACE_WORDS, best_other[0], Num(lead * threshold))))
    elif best_other is not None and best_other[1] >= 1.0 and best_other[1] >= mine:
        gap = best_other[1] - mine
        need = gap * threshold + 1.0
        severity = "élevée" if gap < close else "moyenne"
        headline = Msg(LEADS_WORDS, best_other[0], Num(need))
        reasons.append(Reason("other", Msg(CROSSED_WORDS, best_other[0])))
    else:
        need = (1.0 - mine) * threshold
        severity = "moyenne" if mine * threshold >= rules.control.conflict_threshold else "info"
        headline = Msg(TO_THRESHOLD_WORDS, Num(need))
        if best_other is not None and best_other[1] * threshold >= rules.control.conflict_threshold:
            # un conflit demande `conflict_min_powers` puissances au seuil, dont la tienne (refcard d'Ian Doncaster,
            # « including yours », comme `loops.in_conflict`) : une autre seule au seuil n'en ouvre pas (D195)
            reached = {p for p, v in system.conflict.items() if v * threshold >= rules.control.conflict_threshold}
            if prefs.power in reached and len(reached) >= rules.control.conflict_min_powers:
                words = CONFLICT_OPEN_WORDS
            else:
                words = CONFLICT_PASSED_WORDS
            reasons.append(Reason("other", Msg(words, best_other[0], Pct(best_other[1], 0))))
    if severity == "info" and not pinned:
        return None
    reasons.append(Reason("other", Msg(PROGRESS_WORDS, Of(prefs.power), Pct(mine, 0), Num(threshold))))
    # en acquisition aussi, abattre un agent ou pirater un écran est un crime : la règle de la faction suivie vaut
    rule = jurisdiction(ctx, system, faction, "acquisition")
    if faction:
        reasons.extend(_avoided_reasons(rules, rule, faction, _ethos_keys(rules, prefs.power, "acquisition")))
    if pinned:
        reasons.append(_target_reason(prefs, system.address))
    metrics = [
        Metric("race", p, Msg(RACE_WORDS, Pct(v, 0), Num(v * threshold))) for p, v in [(prefs.power, mine), *others[:3]]
    ]
    acquisition_rate = ctx.merit_rate(system, "acquisition")
    raw = {"race": float(mine)}
    if need > 0:
        metrics.append(Metric("useful", Msg(USEFUL_LABEL), Msg(NEED_WORDS, Num(need), Num(need * acquisition_rate))))
        raw["useful"] = float(need)
    ethos = _ethos(rules, prefs.power, "acquisition", avoided=rule.avoided)
    actions: list[Any] = [
        Msg(ACQUISITION_ETHOS_WORDS, Join(ethos), Of(prefs.power)) if ethos else Msg(ACQUISITION_WORDS)
    ]
    worth = rules.strategy.target_weight if pinned else 1.0
    priority = SEVERITY_WEIGHT[severity] * worth / (1.0 + need / rules.strategy.effort_scale_cp)
    card = Card(
        key=f"acq:{system.address}",
        section="acquire_now",
        address=system.address,
        name=system.name,
        severity=severity,
        priority=round(priority, 4),
        headline=headline,
        badges=[_state("Unoccupied"), prefs.power],
        metrics=metrics,
        raw=raw,
        reasons=reasons,
        actions=actions,
        distance_ly=ctx.distance(system.position),
        observed_at=iso_utc(system.observed_at) if system.observed_at else None,
        age_hours=age,
        pinned=pinned,
        power=None,
        state="Unoccupied",
        kind="acquisition",
        need_cp=need or None,
        need_merits=need * acquisition_rate or None,
        effort_activity="acquisition",
    )
    _apply_jurisdiction(card, rules, rule, faction, "acquisition", None)
    return card


# --- BGS de la faction suivie ----------------------------------------------------------------------------------


@dataclass(slots=True)
class FactionRow:
    faction: str
    influence: float | None
    state: str | None
    active: list[str]
    pending: list[str]
    recovering: list[str]
    observed_at: str | None
    allegiance: str | None = None  # Empire, Federation, Alliance, Independent… telle que le jeu l'écrit
    government: str | None = None  # Corporate, Patronage, Anarchy…


WHO_WORDS = N_("{0} ({1})")


def who(name: str, allegiance: str | None, government: str | None) -> Any:
    """Format a faction's name, allegiance and government using the caller's game terminology."""
    known = [Term(family, key) for family, key in (("allegiance", allegiance), ("government", government)) if key]
    return Msg(WHO_WORDS, name, Join(known)) if known else name


def _who(row: FactionRow | None) -> Any:
    if row is None:
        return "?"
    return who(row.faction, row.allegiance, row.government)


@dataclass(slots=True)
class Run:
    first: datetime
    last: datetime
    influence: float | None
    active: list[str]
    pending: list[str]
    controlling: bool


@dataclass(slots=True)
class FactionSystem:
    address: int
    name: str
    position: tuple[float, float, float] | None
    controller: str | None
    government: str | None
    population: int | None
    power: str | None
    pp_state: str | None
    rows: list[FactionRow]
    runs: dict[str, list[Run]] = field(default_factory=dict)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    # les mêmes suites sur la fenêtre plus longue de l'heure du tick (`tick_history_days`) ; vide : `runs`
    tick_runs: dict[str, list[Run]] = field(default_factory=dict)
    disputed_factions: set[str] = field(default_factory=set)


def _faction_systems(
    conn: sqlite3.Connection,
    faction: str | None,
    now: datetime,
    days: int,
    extra: Iterable[int] = (),
    tick_days: int | None = None,
    *,
    history_address: int | None = None,
    controlled_only: bool = False,
) -> dict[int, FactionSystem]:
    """Systèmes où la faction est présente (et `extra`), avec toutes leurs factions, leur historique et leurs
    conflits des `days` derniers jours ; avec `tick_days`, plus long, l'historique de cette fenêtre-là sert à l'heure
    du tick BGS (`tick_runs`), sans rien changer aux tendances."""
    addresses = set(extra)
    if faction is not None:
        addresses.update(
            int(row[0])
            for row in conn.execute("SELECT system_address FROM system_factions WHERE faction = ?", (faction,))
        )
    if not addresses:
        return {}
    out: dict[int, FactionSystem] = {}
    marks_list = sorted(addresses)
    for chunk in _chunks(marks_list, 500):
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT system_address, name, x, y, z, controlling_faction, government, population, controlling_power,"
            f" powerplay_state FROM systems WHERE system_address IN ({marks})",
            chunk,
        ):
            # Neither a station owner nor the influence leader establishes system control.
            if controlled_only and not same_faction(row["controlling_faction"], faction):
                continue
            position = (float(row[2]), float(row[3]), float(row[4])) if row[2] is not None else None
            out[int(row[0])] = FactionSystem(
                address=int(row[0]),
                name=str(row[1] or row[0]),
                position=position,
                controller=row[5],
                government=row[6],
                population=int(row[7]) if row[7] is not None else None,
                power=canonical_power(row[8]),
                pp_state=row[9],
                rows=[],
            )
        for row in conn.execute(
            f"SELECT system_address, faction, influence, state, active_states, pending_states, recovering_states,"
            f" observed_at FROM system_factions WHERE system_address IN ({marks})",
            chunk,
        ):
            system = out.get(int(row[0]))
            if system is not None:
                system.rows.append(
                    FactionRow(
                        faction=str(row[1]),
                        influence=float(row[2]) if row[2] is not None else None,
                        state=row[3],
                        active=bgs_states(_loads(row[4]) or []),
                        pending=bgs_states(_loads(row[5]) or []),
                        recovering=bgs_states(_loads(row[6]) or []),
                        observed_at=row[7],
                    )
                )
    details = repo.faction_details(conn, {row.faction for system in out.values() for row in system.rows})
    for system in out.values():
        for row in system.rows:
            row.allegiance, row.government = details.get(row.faction, (None, None))
            if row.government is None and same_faction(row.faction, system.controller):
                row.government = game_word(system.government)  # le gouvernement du système est celui du contrôleur
    since = iso_utc(now - timedelta(days=days))
    longer = tick_days is not None and tick_days > days
    read_since = iso_utc(now - timedelta(days=tick_days)) if longer and tick_days is not None else since
    if controlled_only:
        marks_list = sorted(out)
    if history_address is not None:
        marks_list = [history_address] if history_address in out else []
    if _table_exists(conn, "faction_history"):
        for chunk in _chunks(marks_list, 500):
            marks = ", ".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT system_address, faction, influence, active_states, pending_states, controlling, first_seen_at,"
                f" last_seen_at FROM faction_history WHERE system_address IN ({marks}) AND last_seen_at >= ?"
                " ORDER BY first_seen_at",
                (*chunk, read_since),
            ):
                system = out.get(int(row[0]))
                first, last = _parse(row[6]), _parse(row[7])
                if system is None or first is None or last is None:
                    continue
                run = Run(
                    first=first,
                    last=last,
                    influence=float(row[2]) if row[2] is not None else None,
                    active=bgs_states(_loads(row[3]) or []),
                    pending=bgs_states(_loads(row[4]) or []),
                    controlling=bool(row[5]),
                )
                if longer:
                    system.tick_runs.setdefault(str(row[1]), []).append(run)
                if str(row[7]) >= since:
                    system.runs.setdefault(str(row[1]), []).append(run)
    if _table_exists(conn, "conflict_history"):
        # Include the entire first UTC second in SQL. A fractional stamp sorts
        # before the same whole second ending in Z. Compare instants below.
        cutoff = now - timedelta(days=days)
        first_second = since.removesuffix("Z")
        for chunk in _chunks(marks_list, 500):
            marks = ", ".join("?" for _ in chunk)
            # Type belongs to a report. A change of type cannot keep an older report alive.
            latest: dict[tuple[int, str, str], dict[str, Any]] = {}
            ambiguous: set[tuple[int, str, str]] = set()

            def signature(entry: Mapping[str, Any]) -> tuple[Any, ...]:
                sides = sorted(
                    [
                        (
                            faction_key(str(entry[f"faction{side}"])),
                            conflict_days(entry[f"won_days{side}"]),
                            entry[f"stake{side}"],
                        )
                        for side in (1, 2)
                    ],
                    key=lambda side: side[0],
                )
                return (terms.canonical("war_type", entry["war_type"]), entry["status"], *sides)

            for row in conn.execute(
                f"SELECT system_address, war_type, status, faction1, stake1, won_days1, faction2, stake2, won_days2,"
                f" first_seen_at, last_seen_at FROM conflict_history WHERE system_address IN ({marks})"
                " AND last_seen_at >= ? ORDER BY last_seen_at",
                (*chunk, first_second),
            ):
                one, two = sorted((faction_key(str(row[3])), faction_key(str(row[6]))))
                key = (int(row[0]), one, two)
                previous = latest.get(key)
                moment = _parse(row[10])
                if moment is not None and moment < cutoff:
                    continue
                previous_moment = _parse(previous["last_seen_at"]) if previous is not None else None
                if previous is not None and moment == previous_moment:
                    if signature(dict(row)) != signature(previous):
                        ambiguous.add(key)
                elif previous is None or (moment is not None and (previous_moment is None or moment > previous_moment)):
                    latest[key] = dict(row)
                    ambiguous.discard(key)
            for key, conflict in latest.items():
                address, one, two = key
                if address not in out:
                    continue
                if key in ambiguous:
                    if one and two and one != two:
                        out[address].disputed_factions.update((one, two))
                    continue
                out[address].conflicts.append(conflict)
    return out


def _chunks(values: Sequence[int], size: int) -> Iterable[list[int]]:
    for index in range(0, len(values), size):
        yield list(values[index : index + size])


def influence_changes(runs: Sequence[Run]) -> list[tuple[datetime, datetime, float, float]]:
    """Changements d'influence d'une faction : (dernier relevé ancien, premier nouveau, avant, après)."""
    series = influence.periods(runs)
    return [
        (older.last, newer.first, older.influence, newer.influence)
        for older, newer in pairwise(series)
        if older.influence is not None and newer.influence is not None
    ]


def influence_at(runs: Sequence[Run], moment: datetime) -> float | None:
    return influence.at(runs, moment)


def tick_intervals(system: FactionSystem) -> set[tuple[datetime, datetime]]:
    """Les changements d'influence d'un système, chacun borné entre le dernier relevé ancien et le premier nouveau,
    dédoublonnés entre factions (un tick les change toutes à la fois). Un retour à une valeur de la même faction vue
    dans les 48 heures précédentes n'est pas un tick mais le relevé périmé d'un client (4,5 % des changements de la
    base réelle, le 25/09/2026) : écarté."""
    found: set[tuple[datetime, datetime]] = set()
    for runs in (system.tick_runs or system.runs).values():
        seen: list[tuple[float, datetime]] = []
        previous: influence.Period | None = None
        for run in influence.periods(runs):
            if run.influence is None:
                previous = None
                continue
            if previous is not None:
                stale = any(
                    abs(run.influence - value) < influence.PRECISION
                    and (run.first - at).total_seconds() < TICK_STALE_HOURS * 3600
                    for value, at in seen[:-1]
                )
                if not stale:
                    found.add((previous.last, run.first))
            seen.append((run.influence, run.last))
            previous = run
    return found


def tick_bounds(tick: tuple[str, float]) -> tuple[str, str]:
    """Début et fin de la fenêtre d'un tick BGS estimé (heure, marge), en heures UTC « HH:MM » : rendre avant le
    début."""
    hours, minutes = (int(part) for part in tick[0].split(":"))
    half = int(round(tick[1] * 60))
    start = (hours * 60 + minutes - half) % DAY_MINUTES
    end = (hours * 60 + minutes + half) % DAY_MINUTES
    return f"{start // 60:02d}:{start % 60:02d}", f"{end // 60:02d}:{end % 60:02d}"


def tick_estimate(system: FactionSystem) -> tuple[str, float] | None:
    """Heure (UTC) du tick BGS d'un système et sa marge en heures (« 14:20 », 0,5), ou None tant que l'historique ne la
    fixe pas.

    Chaque système tique une fois par jour à une heure qui lui est propre, stable à une vingtaine de minutes près.
    Chaque changement d'influence la borne entre deux relevés ; ramenées sur une journée, ces bornes se recoupent à
    l'heure du tick, même larges (un système visité deux fois par jour la borne encore). L'estimation est l'arc de la
    journée que couvrent le plus de changements bornés à 16 h près : au moins deux, et 60 % d'entre eux ; un seul arc
    (sinon, ambigu) ; marge de 3 h au plus. Contrôlé le 25/09/2026 sur la base réelle : 84 systèmes sur 86 à moins d'une
    heure de l'heure que donnent leurs changements bornés à 2 h près ; tirée de deux changements seulement, l'heure
    tombe dans sa marge annoncée 93 fois sur 100. La première méthode (changements bornés à 4 h près, un par jour,
    moyenne circulaire) ne fixait l'heure que de 5 des 164 systèmes d'une faction suivie ; celle-ci, de 29
    (bornés à 12 h près : 25 systèmes, marge tenue 93 fois sur 100 ; à 16 h : 91 fois sur 100)."""
    usable = [
        (before, after)
        for before, after in tick_intervals(system)
        if 0 < (after - before).total_seconds() <= TICK_INTERVAL_HOURS * 3600
    ]
    if len(usable) < TICK_MIN_AGREEING:
        return None
    delta = [0] * (DAY_MINUTES + 1)
    for before, after in usable:
        first = before.hour * 60 + before.minute
        end = first + math.ceil((after - before).total_seconds() / 60.0)  # minute de fin exclue
        delta[first] += 1
        if end <= DAY_MINUTES:
            delta[end] -= 1
        else:  # l'intervalle passe minuit
            delta[DAY_MINUTES] -= 1
            delta[0] += 1
            delta[end - DAY_MINUTES] -= 1
    counts: list[int] = []
    running = 0
    for minute in range(DAY_MINUTES):
        running += delta[minute]
        counts.append(running)
    best = max(counts)
    if best < TICK_MIN_AGREEING or best < TICK_MIN_SHARE * len(usable):
        return None
    starts = [m for m in range(DAY_MINUTES) if counts[m] == best and counts[m - 1] != best]
    if not starts or len(starts) > 1:
        return None  # toute la journée, ou deux heures possibles : rien de sûr
    length = 0
    while length < DAY_MINUTES and counts[(starts[0] + length) % DAY_MINUTES] == best:
        length += 1
    margin = length / 2 / 60.0
    if margin > TICK_MAX_MARGIN_HOURS:
        return None
    middle = int(round(starts[0] + length / 2)) % DAY_MINUTES
    return f"{middle // 60:02d}:{middle % 60:02d}", margin


@dataclass(slots=True)
class Standing:
    """Où en est une faction dans un système : son rang, ses rivales, ses variations d'influence."""

    mine: FactionRow
    others: list[FactionRow]
    controlling: bool
    rank: int
    second: FactionRow | None
    controller: FactionRow | None
    runs: list[Run]
    last_change: tuple[datetime, datetime, float, float] | None
    delta_tick: float | None
    delta_week: float | None

    @property
    def gap(self) -> float | None:
        """Influence of the followed faction minus that of its rival, regardless of who controls the system."""
        influence = self.mine.influence or 0.0
        if self.controlling:
            return influence - (self.second.influence or 0.0) if self.second is not None else None
        return influence - (self.controller.influence or 0.0) if self.controller is not None else None


def _standing(system: FactionSystem, faction: str, now: datetime) -> Standing | None:
    mine = next((row for row in system.rows if same_faction(row.faction, faction)), None)
    if mine is None or mine.influence is None:
        return None
    others = sorted(
        (row for row in system.rows if row is not mine and row.influence is not None),
        key=lambda row: -(row.influence or 0.0),
    )
    runs = next((runs for name, runs in system.runs.items() if same_faction(name, faction)), [])
    changes = influence_changes(runs)
    last_change = changes[-1] if changes else None
    reference = influence_at(runs, max(runs[0].first, now - timedelta(days=7))) if runs else None
    return Standing(
        mine=mine,
        others=others,
        controlling=same_faction(system.controller, faction),
        rank=1 + sum(1 for row in others if (row.influence or 0.0) > mine.influence),
        second=others[0] if others else None,
        controller=next((row for row in others if same_faction(row.faction, system.controller)), None),
        runs=runs,
        last_change=last_change,
        delta_tick=(last_change[3] - last_change[2]) if last_change else None,
        delta_week=mine.influence - reference if reference is not None else None,
    )


def _faction_government(systems: Mapping[int, FactionSystem], faction: str) -> str | None:
    """Gouvernement de la faction : celui que le jeu écrit pour elle, à défaut celui d'un système qu'elle contrôle."""
    counts: dict[str, int] = defaultdict(int)
    for system in systems.values():
        for row in system.rows:
            if same_faction(row.faction, faction) and row.government:
                key = terms.canonical("government", row.government) or row.government
                counts[key] += 1
    high = max(counts.values(), default=0)
    leaders = [key for key, count in counts.items() if count == high]
    return leaders[0] if len(leaders) == 1 else None


def _expansion_source_count(systems: Mapping[int, FactionSystem], faction: str, threshold: float) -> int:
    return sum(
        1
        for system in systems.values()
        for row in system.rows
        if same_faction(row.faction, faction) and (row.influence or 0.0) >= threshold
    )


def _war_type(value: str | None) -> str:
    """Le type d'un conflit (« war », « civilwar », « election » des journaux, ou l'état de faction qui le porte : War,
    CivilWar, Election) dans les termes du texte français : « guerre », « guerre civile », « élection » (famille
    `war_type`, distincte des états BGS)."""
    return terms.term("war_type", value, TERMS)


def _war(value: str | None) -> Term:
    """Le même type de conflit dans une carte ou une page, rendu dans les termes de qui la montre."""
    return Term("war_type", value)


CONFLICT_KINDS = ("election", "war", "either")
EITHER_WORDS = N_("{0} ou {1}")


def _conflict_kind(first: str | None, second: str | None, rules: BgsStrategyRules) -> str:
    """Forecast a possible type without inferring eligibility or a start date."""
    left, right = terms.canonical("government", first), terms.canonical("government", second)
    if left is None or right is None:
        return "either"
    # A missing classification (including older private rules) or overlapping
    # families cannot establish a single type.
    for key in (left, right):
        if key not in rules.combat_only and sum(key in group for group in rules.election_groups) != 1:
            return "either"
    if any(left in group and right in group for group in rules.election_groups):
        return "election"
    return "war"


def _conflict_forecast(
    system: FactionSystem, mine: FactionRow, rival: FactionRow, government: str | None, rules: BgsStrategyRules
) -> str | None:
    """Keep the influence comparison but never forecast over a received conflict."""
    for row in (mine, rival):
        if row.influence is None or row.influence <= rules.conflict_floor:
            return None
        if faction_key(row.faction) in system.disputed_factions:
            return None
        if any(state in row.active or state in row.pending for state in CONFLICT_STATES):
            return None
        if any(conflict_details(entry, row.faction) is not None for entry in system.conflicts):
            return None
    return _conflict_kind(mine.government or government, rival.government, rules)


def conflict_msg(kind: Any) -> Any:
    """Le mot d'un conflit (`CONFLICT_KINDS`) : « élection », « guerre », « élection ou guerre » ; une valeur d'avant
    les codes reste telle quelle."""
    if kind == "either":
        return Msg(EITHER_WORDS, _war("election"), _war("war"))
    if kind in ("election", "war"):
        return _war(kind)
    return str(kind or "?")


PENDING_WORDS = N_("en attente")


def conflict_days(value: Any) -> int | None:
    """Receive a genuine non-negative day count without repairing unknown values."""
    return value if type(value) is int and value >= 0 else None


def conflict_details(entry: Mapping[str, Any], faction: str) -> dict[str, Any] | None:
    """Qualify one paired conflict for both the card and public alerts."""
    first, second = entry.get("faction1"), entry.get("faction2")
    status = entry.get("status")
    if (
        type(first) is not str
        or type(second) is not str
        or not first.strip()
        or not second.strip()
        or same_faction(first, second)
        or status not in ("active", "pending")
    ):
        return None
    ours_first = same_faction(first, faction)
    if not ours_first and not same_faction(second, faction):
        return None

    won = conflict_days(entry.get("won_days1" if ours_first else "won_days2"))
    lost = conflict_days(entry.get("won_days2" if ours_first else "won_days1"))
    critical = lost is not None and (lost >= 3 or (won is not None and lost - won >= 2))
    observed = entry.get("last_seen_at")
    moment = _parse(observed) if type(observed) is str else None
    return {
        "faction": faction,
        "rival": second if ours_first else first,
        "war_type": terms.canonical("war_type", entry.get("war_type")),
        "status": status,
        "won_days": won,
        "lost_days": lost,
        "stake": entry.get("stake1" if ours_first else "stake2"),
        "rival_stake": entry.get("stake2" if ours_first else "stake1"),
        "severity": "critique" if critical else "élevée",
        "observed_at": observed if moment is not None else None,
    }


def _conflict_status(active: bool) -> Msg:
    """« en cours » d'un conflit (son contexte le distingue de celui d'une tâche : « under way », non « running »), ou
    « en attente »."""
    return Ctx("conflit", "en cours") if active else Msg(PENDING_WORDS)


CONFLICT_WORDS = N_("conflit")
CONFLICT_HEADLINE_WORDS = N_("{0} contre {1} : {2}–{3} ({4})")
CONFLICT_REASON_WORDS = Nn_(
    "{0} {1} contre {2}, {3} jour gagné contre {4}.",
    "{0} {1} contre {2}, {3} jours gagnés contre {4}.",
)
STAKE_WORDS = N_("En jeu pour {0} : {1}.")
THEIR_STAKE_WORDS = N_("À gagner : {0}.")
CONTROLLER_ENGAGED_WORDS = N_("Contrôleur engagé : le contrôle du système est en jeu.")
AGAINST_CONTROLLER_WORDS = N_("Contre le contrôleur : la victoire donne le contrôle du système à {0}.")
ELECTION_ACTION = N_("Élection : missions non combattantes, commerce et exploration pour elle, avant le tick local.")
WAR_ACTION = N_("Soutiens son camp dans les zones de conflit et les missions de combat associées.")
PENDING_CONFLICT_ACTION = N_("Prépare-toi et attends la confirmation du début du conflit avant d’agir.")
VERIFY_CONFLICT_ACTION = N_("Vérifie le type de conflit, sa phase et les deux camps avant d’agir.")
UNKNOWN_SCORE_WORDS = N_("{0} {1}, score inconnu")
FROM_STATES_WORDS = N_(
    "{0} {1} d'après ses états : l'adversaire, les enjeux et les jours gagnés arrivent avec l'historique des conflits"
    " (archives EDDN ou prochain saut relayé)."
)
OBSERVED_RETREAT_WORDS = N_("retrait {0} à {1} d’influence")
RETREAT_WORDS = N_("risque de retrait à {0} d’influence")
RETREAT_REASON = N_(
    "Sous {0} d’influence, une faction non native risque un retrait. Vérifie son origine et son état en jeu."
)
RETREAT_ACTION = N_("Missions, commerce et exploration pour elle ici, chaque jour avant le tick local.")
DROP_WORDS = N_("{0} au dernier tick")
THREATENED_WORDS = N_("contrôle menacé : {0} d'avance sur {1}")
OUTRUN_WORDS = N_("contrôle encore, mais devancée de {0} par {1}")
SIGNS_WORDS = N_("{0} à surveiller")
MARGIN_ON_WORDS = N_("marge de {0} sur {1}")
WEEK_DROP_WORDS = N_("{0} en une semaine")
NEAR_RETREAT_WORDS = N_("proche de la retraite : {0}")
UNDERMINED_HELD_WORDS = N_("déstabilisation Powerplay en cours dans un système qu'elle contrôle")
WITHIN_REACH_WORDS = N_("contrôle à portée, écart de {0} avec {1}")
COUP_WORDS = N_("À {0} sans contrôler le système, surveiller une possible prise de contrôle")
EXPANSION_SOURCE_WORDS = N_("source d'expansion possible")
EXPANSION_NEAR_WORDS = N_("Approche du seuil indicatif d’expansion")
CONTROL_WORDS = N_("contrôle")
CONTROLLER_WORDS = N_("contrôleur")
STANDING_WORDS = N_("{0}, {1}")
LEAD_REASON = N_("Contrôle avec {0} d'avance sur {1} ; objectif {2} ou plus, avec une faction amie en deuxième place")
PASSED_REASON = N_("{0} la dépasse de {1} sans contrôler")
BEHIND_REASON = N_("{0}, à {1} du contrôleur {2}")
FORECAST_REASON = N_("{0} ; conflit possible : {1}.")
LAST_CHANGE_WORDS = N_("Dernier changement : {0} le {1} UTC.")
WEEK_WORDS = N_("Sur sept jours : {0}.")
UNDERMINING_CHANGE_WORDS = N_(
    "La sape Powerplay atteint {0} pts en {1} h. Ce chiffre ne permet pas d’attribuer une baisse d’influence "
    "à une attaque."
)
ABOVE_WORDS = N_("Emerit signale les départs d’expansion possibles à partir de {0} d’influence.")
SOURCES_COUNT_WORDS = N_(
    "L’expansion pourrait partir de l’un de ces {0} systèmes candidats. Aucun départ n’est confirmé."
)
PENDING_REASON = N_("En attente : {0}.")
PUSH_ACTION = N_(
    "Soutiens {0} par ses missions, le commerce rentable et l’exploration à ses stations ou les primes "
    "qu’elle émet. Surveille l’écart avec le contrôleur."
)
HELP_ACTION = N_(
    "Aider {0} : ses missions, le commerce rentable et les données d'exploration à ses stations, ses primes ; jamais"
    " de meurtres de ses vaisseaux ni de missions échouées."
)
HAND_IN_ACTION = N_("Rends tes missions avant {0} UTC. Fenêtre estimée du tick local de {0} à {1} UTC.")
INFLUENCE_LABEL = N_("Influence")
SECOND_LABEL = N_("Rivale")
CONTROLLER_LABEL = N_("Contrôleur")
LAST_TICK_LABEL = N_("Dernier tick")
WEEK_LABEL = N_("7 jours")
STATES_LABEL = N_("États")
STATES_PENDING_WORDS = N_("{0} ; en attente : {1}")
SEVERAL_RIVALS_WORDS = N_("Plusieurs rivales gagnent de l’influence. La cause de la baisse reste inconnue.")
ONE_RIVAL_WORDS = N_("Une seule rivale observée monte ({0}, {1}). La cause reste inconnue.")


UNCONFIRMED_PHASE = N_("Conflit à vérifier, score inconnu")
UNCONFIRMED_REASON = N_("Les relevés ne confirment pas la phase du conflit. Vérifie la situation en jeu.")


def _unpaired_states(system: FactionSystem, mine: FactionRow) -> FactionRow:
    """Withhold disputed conflict phases from the display, preserving all other observations."""
    ongoing = [key for key in (*mine.active, *mine.pending) if key in CONFLICT_STATES]
    if not ongoing:
        return mine
    disputed = (
        faction_key(mine.faction) in system.disputed_factions or len(ongoing) != 1 or ongoing[0] in mine.recovering
    )
    observed = _parse(mine.observed_at)
    for report in system.conflicts:
        if not any(same_faction(mine.faction, report[key]) for key in ("faction1", "faction2")):
            continue
        latest = _parse(report["last_seen_at"])
        if latest is None or observed is None or latest >= observed:
            disputed = True
            break
    if not disputed:
        return mine
    return replace(
        mine,
        active=[key for key in mine.active if key not in CONFLICT_STATES],
        pending=[key for key in mine.pending if key not in CONFLICT_STATES],
    )


def _conflict_advice(ctx: _Context, system: FactionSystem, mine: FactionRow, conflict: Mapping[str, Any] | None) -> Msg:
    """Keep reports visible even when the evidence is too weak to suggest an activity."""

    def recent(moment: datetime) -> bool:
        return 0 <= (ctx.now - moment).total_seconds() <= ctx.rules.strategy.stale_hours * 3600

    observed = _parse(mine.observed_at)
    if observed is None or not recent(observed) or faction_key(mine.faction) in system.disputed_factions:
        return Msg(VERIFY_CONFLICT_ACTION)
    if conflict is None:
        if any(state in mine.pending for state in CONFLICT_STATES):
            return Msg(PENDING_CONFLICT_ACTION)
        return Msg(VERIFY_CONFLICT_ACTION)
    paired = _parse(conflict["observed_at"])
    kind = conflict["war_type"]
    state = ctx.rules.bgs_goals.conflict_state(kind or "")
    if state is None or paired is None or not recent(paired):
        return Msg(VERIFY_CONFLICT_ACTION)
    peers = [row for row in system.rows if same_faction(row.faction, conflict["rival"])]
    if len(peers) != 1 or faction_key(peers[0].faction) in system.disputed_factions:
        return Msg(VERIFY_CONFLICT_ACTION)
    # A newer state alone cannot establish that the opponent is still the same.
    rival_observed = _parse(peers[0].observed_at)
    if rival_observed is None or not recent(rival_observed) or paired < max(observed, rival_observed):
        return Msg(VERIFY_CONFLICT_ACTION)
    for row in (mine, peers[0]):
        phases = [
            (phase, key)
            for phase, values in (("pending", row.pending), ("active", row.active))
            for key in CONFLICT_STATES
            if key in values
        ]
        if phases != [(conflict["status"], state.key)] or state.key in row.recovering:
            return Msg(VERIFY_CONFLICT_ACTION)
    if conflict["status"] == "pending":
        return Msg(PENDING_CONFLICT_ACTION)
    if kind == "election":
        return Msg(ELECTION_ACTION)
    if kind in ("war", "civilwar"):
        return Msg(WAR_ACTION)
    return Msg(VERIFY_CONFLICT_ACTION)


def _faction_card(
    ctx: _Context,
    system: FactionSystem,
    faction: str,
    government: str | None,
    expansion_sources: int,
    readings: Mapping[int, Reading | None],
) -> Card | None:
    rules = ctx.rules.strategy.bgs
    standing = _standing(system, faction, ctx.now)
    if standing is None:
        return None
    mine, second, controller = standing.mine, standing.second, standing.controller
    controlling, rank = standing.controlling, standing.rank
    other_controls = bool((system.controller or "").strip()) and not controlling
    last_change, delta_tick, delta_week = standing.last_change, standing.delta_tick, standing.delta_week
    assert mine.influence is not None
    pinned = system.address in ctx.prefs.target_systems
    severity = ""
    section = ""
    headline: Msg | None = None
    reasons: list[Reason] = []
    actions: list[Any] = []

    def say_why(text: Any) -> None:
        reasons.append(Reason("other", text))

    live = [detail for entry in system.conflicts if (detail := conflict_details(entry, faction)) is not None]
    for conflict in live:
        opponent = conflict["rival"]
        won, lost_days = conflict["won_days"], conflict["lost_days"]
        shown_won = won if won is not None else Msg(N_("inconnu"))
        shown_lost = lost_days if lost_days is not None else Msg(N_("inconnu"))
        stake, their_stake = conflict["stake"], conflict["rival_stake"]
        war = conflict["war_type"]
        kind: Any = _war(war) if war else Msg(CONFLICT_WORDS)
        status = _conflict_status(conflict.get("status") == "active")
        critical = conflict["severity"] == "critique"
        if not severity or critical:
            severity = "critique" if critical else "élevée"
            section = "faction_now"
            headline = Msg(CONFLICT_HEADLINE_WORDS, kind, opponent, shown_won, shown_lost, status)
        parts: list[Any] = [
            Plural(*CONFLICT_REASON_WORDS, won, Cap(kind), status, opponent, won, lost_days)
            if won is not None and lost_days is not None
            else Msg(CONFLICT_HEADLINE_WORDS, kind, opponent, shown_won, shown_lost, status)
        ]
        if stake:
            parts.append(Msg(STAKE_WORDS, faction, stake))
        if their_stake:
            parts.append(Msg(THEIR_STAKE_WORDS, their_stake))
        say_why(Join(parts, " "))
        if controlling:
            say_why(Msg(CONTROLLER_ENGAGED_WORDS))
        elif same_faction(opponent, system.controller):
            say_why(Msg(AGAINST_CONTROLLER_WORDS, faction))
        actions.append(_conflict_advice(ctx, system, mine, conflict))
    # Only filter the presentation. Forecasts still need both factions' original reports.
    displayed = mine if live else _unpaired_states(system, mine)
    states, pending = set(displayed.active), set(displayed.pending)
    if not live:
        ongoing = [s for s in CONFLICT_STATES if s in states or s in pending]
        if displayed is not mine:
            severity, section = "élevée", "faction_now"
            headline = Msg(UNCONFIRMED_PHASE)
            say_why(Msg(UNCONFIRMED_REASON))
            actions.append(Msg(VERIFY_CONFLICT_ACTION))
        elif ongoing:
            kind = _war(ongoing[0])
            status = _conflict_status(ongoing[0] in states)
            severity, section = "élevée", "faction_now"
            headline = Msg(UNKNOWN_SCORE_WORDS, kind, status)
            say_why(Msg(FROM_STATES_WORDS, Cap(kind), status))
            actions.append(_conflict_advice(ctx, system, mine, None))
        elif faction_key(faction) in system.disputed_factions:
            actions.append(Msg(VERIFY_CONFLICT_ACTION))
    if not severity and (
        "Retreat" in states or "Retreat" in pending or (other_controls and mine.influence < rules.retreat_threshold)
    ):
        severity, section = "critique", "faction_now"
        headline = (
            Msg(OBSERVED_RETREAT_WORDS, _conflict_status("Retreat" in states), Pct(mine.influence))
            if "Retreat" in states or "Retreat" in pending
            else Msg(RETREAT_WORDS, Pct(mine.influence))
        )
        say_why(Msg(RETREAT_REASON, Pct(rules.retreat_threshold)))
        actions.append(Msg(RETREAT_ACTION))
    if not severity and delta_tick is not None and delta_tick <= -rules.drop_alert + EPSILON and last_change:
        age_change = (ctx.now - last_change[1]).total_seconds() / 3600.0
        if age_change <= 36:
            severity, section = "élevée", "faction_now"
            headline = Msg(DROP_WORDS, Pts(delta_tick))
    lead = mine.influence - (second.influence or 0.0) if controlling and second is not None else None
    if not severity and lead is not None and second is not None and lead < rules.margin_alert:
        severity, section = "élevée", "faction_now"
        headline = (
            Msg(THREATENED_WORDS, Pts(lead), second.faction)
            if lead >= 0
            else Msg(OUTRUN_WORDS, Pts(-lead, signed=False), second.faction)
        )
    signs = sorted((states | pending) & set(ATTACK_SIGNS))
    if not severity and signs:
        severity, section = "moyenne", "faction_now"
        headline = Msg(SIGNS_WORDS, Join([Term("bgs_state", s) for s in signs]))
    pp = readings.get(system.address)
    # une sape mesurée sur la fenêtre d'un relevé frais, comme les cartes Powerplay (la fenêtre finit au relevé)
    attacked = (
        pp is not None
        and pp.current
        and pp.age_hours <= ctx.rules.strategy.stale_hours
        and pp.window_undermining is not None
        and pp.window_undermining >= ctx.rules.strategy.attack_min_cp
    )
    if not severity:
        if controlling and second is not None and mine.influence - (second.influence or 0.0) < rules.margin_watch:
            severity, section = "moyenne", "faction_later"
            headline = Msg(MARGIN_ON_WORDS, Pts(mine.influence - (second.influence or 0.0)), second.faction)
        elif delta_week is not None and delta_week <= -2 * rules.drop_alert + EPSILON:
            severity, section = "moyenne", "faction_later"
            headline = Msg(WEEK_DROP_WORDS, Pts(delta_week))
        elif other_controls and mine.influence < rules.retreat_warning:
            severity, section = "moyenne", "faction_later"
            headline = Msg(NEAR_RETREAT_WORDS, Pct(mine.influence))
        elif controlling and attacked:
            severity, section = "moyenne", "faction_later"
            headline = Msg(UNDERMINED_HELD_WORDS)
        elif (
            not controlling
            and controller is not None
            and (controller.influence or 0.0) - mine.influence <= rules.takeover_gap
            and mine.influence >= rules.conflict_floor
            and rank == 2
        ):
            severity, section = "opportunité", "faction_later"
            gap = (controller.influence or 0.0) - mine.influence
            headline = Msg(WITHIN_REACH_WORDS, Pts(gap, signed=False), controller.faction)
        elif other_controls and mine.influence >= rules.coup_threshold:
            severity, section = "opportunité", "faction_later"
            headline = Msg(COUP_WORDS, Pct(mine.influence))
        elif mine.influence >= rules.expansion_watch:
            severity, section = "info", "faction_later"
            words = EXPANSION_SOURCE_WORDS if mine.influence >= rules.expansion_threshold else EXPANSION_NEAR_WORDS
            headline = Msg(words)
        elif pinned:
            severity, section = "info", "faction_later"
            headline = Msg(STANDING_WORDS, Pct(mine.influence), Msg(CONTROL_WORDS) if controlling else Ordinal(rank))
        else:
            return None
    assert headline is not None
    # raisons communes
    rival = second if controlling else controller
    if rival is not None:
        if lead is not None:
            comparison = (
                Msg(LEAD_REASON, Pts(lead), _who(rival), Pts(rules.margin_target))
                if lead >= 0
                else Msg(PASSED_REASON, _who(rival), Pts(-lead, signed=False))
            )
        else:
            gap = (rival.influence or 0.0) - mine.influence
            comparison = Msg(BEHIND_REASON, Ordinal(rank), Pts(gap, signed=False), _who(rival))
        forecast = _conflict_forecast(system, mine, rival, government, rules)
        say_why(Msg(FORECAST_REASON, comparison, conflict_msg(forecast)) if forecast else Msg(N_("{0}."), comparison))
    if delta_tick is not None and last_change is not None:
        say_why(Msg(LAST_CHANGE_WORDS, Pts(delta_tick), DayTime(last_change[1])))
        signature = _rival_changes(system, faction, last_change, rules.drop_alert)
        if signature:
            say_why(signature)
    if delta_week is not None and abs(delta_week) >= rules.drop_alert - EPSILON:
        say_why(Msg(WEEK_WORDS, Pts(delta_week)))
    if attacked and pp is not None:
        say_why(Msg(UNDERMINING_CHANGE_WORDS, Num(pp.window_undermining), ctx.prefs.window_hours))
    if mine.influence >= rules.expansion_threshold:
        parts = [Msg(ABOVE_WORDS, Pct(rules.expansion_threshold, 0))]
        if expansion_sources > 1:
            parts.append(Msg(SOURCES_COUNT_WORDS, expansion_sources))
        say_why(Join(parts, " "))
    if pending:
        say_why(Msg(PENDING_REASON, States(pending)))
    if pinned:
        reasons.append(_target_reason(ctx.prefs, system.address))
    if not actions:
        if severity == "opportunité":
            actions.append(Msg(PUSH_ACTION, faction))
        elif controlling or severity in ("critique", "élevée", "moyenne"):
            actions.append(Msg(HELP_ACTION, faction))
    tick = tick_estimate(system)
    if tick is not None:
        start, end = tick_bounds(tick)
        actions.append(Msg(HAND_IN_ACTION, start, end))
    worth = 2.0 if controlling else 1.0
    if pinned:
        worth *= ctx.rules.strategy.target_weight
    priority = SEVERITY_WEIGHT[severity] * worth
    standing_text = Msg(STANDING_WORDS, Pct(mine.influence), Msg(CONTROLLER_WORDS) if controlling else Ordinal(rank))
    metrics = [Metric("influence", Msg(INFLUENCE_LABEL), standing_text)]
    raw = {"influence": float(mine.influence or 0.0)}
    if second is not None and controlling:
        metrics.append(Metric("second", Msg(SECOND_LABEL), Join((second.faction, Pct(second.influence)), " ")))
        raw["second"] = float(second.influence or 0.0)
    elif controller is not None:
        metrics.append(
            Metric("controller", Msg(CONTROLLER_LABEL), Join((controller.faction, Pct(controller.influence)), " "))
        )
        raw["controller"] = float(controller.influence or 0.0)
    if delta_tick is not None:
        metrics.append(Metric("last_tick", Msg(LAST_TICK_LABEL), Pts(delta_tick)))
        raw["last_tick"] = float(delta_tick)
    if delta_week is not None:
        metrics.append(Metric("week", Msg(WEEK_LABEL), Pts(delta_week)))
        raw["week"] = float(delta_week)
    shown_states = [s for s in displayed.active if s != "None"]
    if shown_states or pending:
        shown: Any = (
            Msg(STATES_PENDING_WORDS, States(shown_states), States(pending)) if pending else States(shown_states)
        )
        metrics.append(Metric("states", Msg(STATES_LABEL), shown))
    observed = max((row.observed_at for row in system.rows if row.observed_at), default=None)
    moment = _parse(observed)
    return Card(
        key=f"bgs:{system.address}",
        section=section,
        address=system.address,
        name=system.name,
        severity=severity,
        priority=round(priority, 4),
        headline=headline,
        badges=[faction if controlling else Join((faction, Ordinal(rank)), " ")]
        + ([_state(system.pp_state), system.power] if system.power else []),
        metrics=metrics,
        raw=raw,
        reasons=reasons,
        actions=actions,
        distance_ly=ctx.distance(system.position),
        observed_at=observed,
        age_hours=(ctx.now - moment).total_seconds() / 3600.0 if moment else None,
        pinned=pinned,
        power=system.power,
        state=system.pp_state,
        kind="bgs",
        bgs_tick=tick[0] if tick else None,
        bgs_tick_margin=round(tick[1], 2) if tick else None,
    )


def _rival_changes(
    system: FactionSystem, faction: str, change: tuple[datetime, datetime, float, float], alert: float
) -> Msg | None:
    """Describe the measured changes without attributing them to particular actions."""
    before, after = change[0], change[1]
    if change[3] - change[2] > -alert + EPSILON:
        return None
    rises: list[tuple[str, float]] = []
    falls = 0
    for name, runs in system.runs.items():
        if same_faction(name, faction):
            continue
        old, new = influence_at(runs, before), influence_at(runs, after)
        if old is None or new is None:
            continue
        if new > old + 1e-6:
            rises.append((name, new - old))
        elif new < old - 1e-6:
            falls += 1
    if len(rises) >= 2 and falls == 0:
        return Msg(SEVERAL_RIVALS_WORDS)
    if len(rises) == 1 and rises[0][1] >= alert - EPSILON:
        return Msg(ONE_RIVAL_WORDS, rises[0][0], Pts(rises[0][1]))
    return None


# --- assemblage --------------------------------------------------------------------------------------------------


def _fall(rules: GameRules, system: PPSystem, value: Reading) -> str | None:
    """« below » sous le plancher, « falling » en chute projetée au tick (déstabilisation réelle), None sinon ; jamais
    pour la capitale, qui ne se renforce ni ne se déstabilise. Le même jugement pour la tuile et la page de la
    puissance."""
    if rules.hq_power(system.name) == system.power:
        return None
    if value.margin < 0:
        return "below"
    if value.projected < 0 and value.pace is not None:
        return "falling"
    return None


@dataclass(frozen=True, slots=True)
class PowerplayWatch:
    """Public watch list. Keep the full galaxy available for support and reach calculations."""

    squad: frozenset[int]
    radius: float | None

    def includes(self, ctx: _Context, system: PPSystem) -> bool:
        if system.address in self.squad:
            return True
        if not same_faction(system.faction, ctx.prefs.faction):
            return False
        distance = ctx.distance(system.position)
        return self.radius is None or distance is None or distance <= self.radius


def build(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    now: datetime | None = None,
    *,
    report_targets: Iterable[int] = (),
    controlled_only: bool = False,
    pp_watch: PowerplayWatch | None = None,
    selection: market_selection.Snapshot | None = None,
    admitted_ranking_run: int | None = None,
) -> dict[str, Any]:
    """Tableau de bord : synthèses, cartes par section (triées), cibles. `report_targets` : cibles d'escadron dont les
    messages Discord Powerplay donnent l'état, calculé à part (`target_cards`). Lecture seule."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    selection = selection or market_selection.load(conn)
    ctx = _observations(conn, rules, prefs, moment)
    faction = prefs.faction
    my_range = _my_range(ctx)
    cards: list[Card] = []
    readings: dict[int, Reading | None] = {}
    mine_total = observed = recent = below = falling = measured = undermined = rising = 0
    # systèmes de ta puissance jugés sous leur plancher sur une progression décodée ou recalculée (écrite enroulée ou
    # au plus bas par le jeu) ; écartés, illisibles
    decoded = unreadable = 0
    blind: list[str] = []
    totals: dict[str, float] = defaultdict(float)
    incomplete = missing_basis = False
    by_state: dict[str, int] = defaultdict(int)
    for system in ctx.systems.values():
        if pp_watch is not None and not pp_watch.includes(ctx, system):
            continue
        if system.power == prefs.power and system.state in CONTROLLED_STATES:
            mine_total += 1
            by_state[system.state] += 1
            value = reading(ctx, system)
            readings[system.address] = value
            decoded += int(value is not None and system.progress_status in CORRECTED)
            unreadable += int(system.progress_status == PROGRESS_UNREADABLE)
            if value is not None and value.current:
                observed += 1
                if system.reinforcement is not None:
                    totals["reinforcement"] += system.reinforcement
                if value.undermining is not None:
                    totals["undermining"] += value.undermining
                if value.erosion is not None:
                    totals["erosion"] += value.erosion
                if value.age_hours <= 24:
                    recent += 1
                # totaux de toute la puissance, hors rayon ; la capitale ne tombe pas et n'est jamais sapée
                fall = _fall(rules, system, value)
                below += int(fall == "below")
                falling += int(fall == "falling")
                # la fenêtre finit au dernier relevé : un relevé de plus de `stale_hours` ne dit rien de la sape
                # récente, comme pour les cartes (« attaqué » demande un relevé frais)
                fresh = value.age_hours <= rules.strategy.stale_hours
                if fresh and rules.hq_power(system.name) != system.power:
                    incomplete |= value.incomplete
                    missing_basis |= not value.incomplete and value.erosion is None
                    if value.window_undermining is not None:
                        measured += 1
                        undermined += int(value.window_undermining >= rules.strategy.attack_min_cp)
                if system.state != "Stronghold" and (system.progress or 0.0) >= 1.0:
                    rising += 1
            else:
                blind.append(system.name)
            if not ctx.in_reach(system.position, system.address):
                continue
            card = _defense_card(ctx, system, faction)
            if card is not None:
                cards.append(card)
        elif system.power and system.power != prefs.power and system.state in CONTROLLED_STATES:
            if system.faction and faction and same_faction(system.faction, faction):
                readings[system.address] = reading(ctx, system)
            if not ctx.in_reach(system.position, system.address):
                continue
            card = _attack_card(ctx, system, faction, system.address in my_range)
            if card is not None:
                cards.append(card)
        elif system.power is None and ctx.in_reach(system.position, system.address):
            card = _acquisition_card(ctx, system, faction)
            if card is not None:
                cards.append(card)
    faction_summary: dict[str, Any] | None = None
    bgs_conflicts: list[dict[str, Any]] = []
    if faction:
        bgs = rules.strategy.bgs
        systems = _faction_systems(
            conn,
            faction,
            moment,
            bgs.history_days,
            prefs.target_systems,
            tick_days=bgs.tick_history_days,
            controlled_only=controlled_only,
        )
        for address, system in systems.items():
            if address not in readings and address in ctx.systems:
                readings[address] = reading(ctx, ctx.systems[address])
            ctx.names.setdefault(address, system.name)
        government = _faction_government(systems, faction)
        sources = _expansion_source_count(systems, faction, bgs.expansion_threshold)
        for system in systems.values():
            if not ctx.in_reach(system.position, system.address):
                continue
            for entry in system.conflicts:
                detail = conflict_details(entry, faction)
                if detail is not None:
                    bgs_conflicts.append({"address": system.address, "name": system.name, **detail})
            card = _faction_card(ctx, system, faction, government, sources, readings)
            if card is not None:
                cards.append(card)
        faction_summary = _faction_summary(ctx, systems, faction, government, sources)
        if controlled_only:
            faction_summary["controlled_only"] = True
    for card in cards:
        card.target = target_kind(prefs, card.address)
    _add_effort_hours(conn, cards, rules, selection=selection, admitted_ranking_run=admitted_ranking_run)
    sections = _sections(cards, faction)
    # les nombres de la tuile sont les comptes des listes du même nom, sur leur périmètre (rayon, cibles, capitale
    # exclue) : jamais un calcul à part
    listed = {str(section["key"]): len(section["cards"]) for section in sections}
    acquisitions = [c for c in cards if c.section == "acquire_now"]
    wanted = sorted({int(address) for address in report_targets})
    valid_run = type(admitted_ranking_run) is int and admitted_ranking_run > 0
    admitted_head = repo.latest_candidate_run(conn) if valid_run else None
    matching_head = admitted_head is not None and int(admitted_head["run_id"]) == admitted_ranking_run
    return {
        "generated_at": iso_utc(moment),
        "market_selection_stamp": selection.stamp,
        "market_selection_pending": not matching_head or not _run_uses_selection(admitted_head, selection),
        "power": prefs.power,
        "faction": faction,
        "window_hours": prefs.window_hours,
        "radius_ly": prefs.radius_ly,
        "reference": prefs.reference_name,
        "target_powers": sorted(prefs.target_powers),
        "cycle": {
            "cycle": ctx.cycle,
            "started_at": iso_utc(ctx.cycle_start),
            "tick_at": iso_utc(ctx.tick),
            "hours_to_tick": round(ctx.hours_to_tick, 2),
        },
        "power_summary": {
            **({"restricted": True} if pp_watch is not None else {}),
            "systems": mine_total,
            "by_state": dict(by_state),
            "observed": observed,
            "recent": recent,
            "blind": len(blind),
            "defend": listed.get("defend_now", 0),
            "verify": listed.get("verify_now", 0),
            # toute la puissance : sous le plancher, en chute projetée, mesurés et sapés sur la fenêtre (sape réelle)
            "below_floor": below,
            "falling": falling,
            "measured": measured,
            "incomplete": incomplete,
            "missing_basis": missing_basis,
            "undermined": undermined,
            "fresh_hours": rules.strategy.stale_hours,  # l'âge au-delà duquel un relevé ne mesure plus la sape récente
            "rising": rising,
            "reinforcement": round(totals["reinforcement"]) if "reinforcement" in totals or not observed else None,
            "undermining": round(totals["undermining"]) if "undermining" in totals or not observed else None,
            "erosion": round(totals["erosion"]) if "erosion" in totals or not observed else None,
            # progressions enroulées sous le plancher : jugées décodées, ou écartées faute de se décoder
            "decoded": decoded,
            "unreadable": unreadable,
            "acquisitions": len(acquisitions),
            "acquired": sum(1 for c in acquisitions if acquired(c)),
        },
        "faction_summary": faction_summary,
        "bgs_conflicts": bgs_conflicts,
        "sections": sections,
        "targets": _targets(ctx, cards),
        # cibles d'escadron (D157) : celles de l'onglet, ou celles des messages quand le calcul se fait sans elles
        "squad_systems": sorted(set(prefs.squad_systems) | set(wanted)),
        "report_targets": [card.as_dict() for card in target_cards(ctx, wanted, faction)] if wanted else [],
    }


def target_cards(ctx: _Context, addresses: Sequence[int], faction: str | None) -> list[Card]:
    """La carte Powerplay de chaque cible d'escadron, telle que l'onglet la montre pour une cible : même quand il n'y a
    rien à signaler (gravité « info »), et sans état Powerplay connu. Elle sert la section « Cibles de l'escadron »
    des messages Powerplay (D157), dont le reste se calcule sans les cibles."""
    chosen = frozenset(int(address) for address in addresses)
    tctx = replace(ctx, prefs=replace(ctx.prefs, target_systems=chosen, squad_systems=chosen, radius_ly=None))
    my_range = _my_range(tctx)
    out: list[Card] = []
    for address in addresses:
        system = ctx.systems.get(int(address))
        card: Card | None = None
        if system is not None and system.state in CONTROLLED_STATES and system.power == ctx.prefs.power:
            card = _defense_card(tctx, system, faction)
        elif system is not None and system.state in CONTROLLED_STATES and system.power:
            card = _attack_card(tctx, system, faction, system.address in my_range)
        elif system is not None and system.power is None:
            card = _acquisition_card(tctx, system, faction)
        if card is None:
            card = _plain_target_card(ctx, int(address), system)
        card.pinned, card.target = True, "squad"
        out.append(card)
    return out


NO_STATE_WORDS = N_("aucun état Powerplay relevé")
NOT_READ_SHORT_WORDS = N_("pas relevé depuis le tick")
CAPITAL_WORDS = N_("capitale {0} : ni renforcée ni déstabilisée")
NOTHING_TO_REPORT = N_("rien à signaler")
UNOCCUPIED_WORDS = N_("inoccupé")


def _plain_target_card(ctx: _Context, address: int, system: PPSystem | None) -> Card:
    """Carte d'une cible que le tableau de bord ne juge pas : capitale, relevé d'un autre cycle, système inconnu."""
    if system is None:
        row = ctx.conn.execute(
            "SELECT name, controlling_power, powerplay_state FROM systems WHERE system_address = ?", (address,)
        ).fetchone()
        name = str(row["name"]) if row is not None and row["name"] else str(address)
        power = canonical_power(row["controlling_power"]) if row is not None else None
        state = row["powerplay_state"] if row is not None else None
        headline = Msg(NO_STATE_WORDS if row is None or not state else NOT_READ_SHORT_WORDS)
        position, observed = None, None
    else:
        name, power, state = system.name, system.power, system.state
        if system.power and ctx.rules.hq_power(system.name) == system.power:
            headline = Msg(CAPITAL_WORDS, Of(system.power or "?"))
        elif system.cycle != ctx.cycle:
            headline = Msg(NOT_READ_WORDS)
        else:
            headline = Msg(NOTHING_TO_REPORT)
        position, observed = system.position, system.observed_at
    return Card(
        key=f"target:{address}",
        section="targets",
        address=address,
        name=name,
        severity="info",
        priority=0.0,
        headline=headline,
        badges=([_state(state)] if state else []) + ([power] if power else []),
        distance_ly=ctx.distance(position),
        observed_at=iso_utc(observed) if observed else None,
        age_hours=(ctx.now - observed).total_seconds() / 3600.0 if observed else None,
        pinned=True,
        target="squad",
        power=power,
        state=state,
    )


def _my_range(ctx: _Context) -> set[int]:
    """Systèmes à portée d'acquisition de ta puissance (Consolidé à 20 al, Défendu à 30 al)."""
    found: set[int] = set()
    for system in ctx.systems.values():
        if system.position is None or system.power == ctx.prefs.power:
            continue
        if ctx.support.near(system.position, ctx.prefs.power):
            found.add(system.address)
    return found


@dataclass(frozen=True, slots=True)
class _Rate:
    """Une activité chiffrée par la dernière table de candidats : clé, nom (un terme, rendu par qui montre la carte),
    mérites par heure."""

    key: str | None
    label: Any
    per_hour: float
    role_context: Any = None


def _rate_label(key: Any, stored: Any) -> Any:
    """Le nom d'une activité chiffrée par la table : son terme d'après la clé (la table range le sien dans les termes
    de l'affichage) ; le libellé rangé pour une clé inconnue."""
    if terms.canonical("activity", key) is not None:
        return Term("activity", key)
    return str(stored) if stored else None


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _effort_rates(row: sqlite3.Row, card: Card, rules: GameRules) -> tuple[_Rate | None, _Rate | None]:
    """(la meilleure activité cochée qui compte ici, la meilleure sans crime) : ni une activité annulée ni une activité
    écartée par la règle de la faction suivie ne chiffrent l'effort (décision 6). Une ligne d'avant les activités
    chiffrées n'a que son activité retenue."""
    scores = [s for s in _json_list(row["activity_scores"]) if isinstance(s, Mapping)]
    ticked = _json_list(row["chosen_activities"])
    usable = [
        _Rate(
            str(s.get("key") or "") or None,
            _rate_label(s.get("key"), s.get("label")),
            float(s["merits_per_hour"]),
            s.get("role_context"),
        )
        for s in scores
        if is_chosen(s, ticked)
        and mining_decision_available(s)
        and not s.get("blocked")
        and not s.get("avoided")
        and str(s.get("key") or "") not in card.avoided
        and isinstance(s.get("merits_per_hour"), int | float)
        and s["merits_per_hour"] > 0
    ]
    if not scores:
        estimate = row["merits_per_hour_est"]
        if isinstance(estimate, int | float) and estimate > 0 and row["best_activity"] not in card.avoided:
            label = _rate_label(row["best_activity"], row["best_activity_label"])
            usable = [_Rate(row["best_activity"], label, float(estimate))]
    if not usable:
        return None, None
    best = max(usable, key=lambda rate: rate.per_hour)
    clean = max((r for r in usable if not _is_crime(rules, r, card)), key=lambda r: r.per_hour, default=None)
    return best, (clean if _is_crime(rules, best, card) else None)


def _add_effort_hours(
    conn: sqlite3.Connection,
    cards: list[Card],
    rules: GameRules,
    *,
    selection: market_selection.Snapshot | None = None,
    admitted_ranking_run: int | None = None,
    private_rate_receipts: list[tuple[str, str | None, _Rate, _Rate | None]] | None = None,
) -> None:
    """Heures d'effort à ton rythme estimé ici par la dernière table de candidats (mérites/h de la meilleure activité),
    quand elle a évalué ce système pour le même type d'activité. Chez la faction suivie (décision 6), l'effort ne se
    chiffre jamais sur une activité écartée ; sur un crime qu'elle enregistre, il le dit et donne à côté la meilleure
    activité sans crime. Une acquisition dont l'évaluation met en tête le minage d'un appui le dit d'abord dans « Que
    faire » (`_mining_plan`) : la carte ne parlait que de l'éthos (vérification de D196, 4 octobre 2026)."""
    if type(admitted_ranking_run) is not int or admitted_ranking_run <= 0:
        return
    wanted = sorted({card.address for card in cards if card.need_merits})
    if not wanted:
        return
    run = repo.latest_candidate_run(conn)
    if run is None or int(run["run_id"]) != admitted_ranking_run:
        return
    selection = selection or market_selection.load(conn)
    if not _run_uses_selection(run, selection):
        return
    rows: dict[int, sqlite3.Row] = {}
    for chunk in _chunks(wanted, 500):
        marks = ", ".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT system_address, json_extract(evidence, '$.merits_per_hour_est') AS merits_per_hour_est,"
            f" json_extract(evidence, '$.best_activity') AS best_activity,"
            f" json_extract(evidence, '$.best_activity_label') AS best_activity_label,"
            f" json_extract(evidence, '$.pp_activity') AS pp_activity,"
            f" json_extract(evidence, '$.activity_scores') AS activity_scores,"
            f" json_extract(evidence, '$.chosen_activities') AS chosen_activities,"
            f" best_commodity, best_station, json_extract(evidence, '$.best_method') AS best_method,"
            f" json_extract(evidence, '$.site_label') AS site_label,"
            f" json_extract(evidence, '$.site_display') AS site_display,"
            f" json_extract(evidence, '$.score_confidence') AS score_confidence,"
            f" json_extract(evidence, '$.acquisition_source.name') AS support"
            f" FROM candidates WHERE run_id = ? AND system_address IN ({marks}) AND status != 'exclu'",
            (int(run["run_id"]), *chunk),
        ):
            rows[int(row["system_address"])] = row
    for card in cards:
        row = rows.get(card.address)
        if row is None or not card.need_merits or row["pp_activity"] != card.effort_activity:
            continue
        best, clean = _effort_rates(row, card, rules)
        if best is None:
            continue
        if private_rate_receipts is not None:
            private_rate_receipts.append((card.key, row["best_method"], best, clean))
        plan = _mining_plan(row, best)
        if plan:
            card.private_actions.insert(0, plan)
        text: Msg = Msg(EFFORT_WORDS, Dur(card.need_merits / best.per_hour), Num(best.per_hour))
        if card.jurisdiction and _is_crime(rules, best, card):
            # A crime is recorded by the local jurisdiction or, for a hacked display, the port owner.
            activity = rules.activities.get(best.key or "")
            owner = card.jurisdiction if activity is None or activity.followed_faction_owner == "system" else None
            text = Msg(CRIME_WORDS, text, best.label or best.key, owner or Msg(PORT_OWNER_WORDS))
            if clean is not None:
                text = Msg(
                    CLEAN_WORDS,
                    text,
                    Dur(card.need_merits / clean.per_hour),
                    Num(clean.per_hour),
                    clean.label or clean.key,
                )
        elif best.label:
            text = Msg(WHO_WORDS, text, best.label)
        card.metrics.append(Metric("effort", Msg(EFFORT_LABEL), text))
        card.raw["effort"] = float(card.need_merits / best.per_hour)


EFFORT_LABEL = N_("Effort")
EFFORT_WORDS = N_("≈ {0} à {1} mérites/h")
CRIME_WORDS = N_("{0} ({1}, crime enregistré par {2})")
PORT_OWNER_WORDS = N_("le propriétaire du port")
CLEAN_WORDS = N_("{0} · sans crime : ≈ {1} à {2} mérites/h ({3})")
MINING_PLAN_WORDS = N_("Miner {0} à {1}{2} et la vendre ici{3} : ≈ {4} mérites/h{5}, en tête de l'évaluation.")
RHINO_SITE_WORDS = N_(" (au Rhino sur {0})")
RHINO_WORDS = N_(" (au Rhino)")
SITE_WORDS = N_(" ({0})")
AT_STATION_WORDS = N_(" à {0}")
CONFIDENCE_WORDS = N_(" (confiance {0})")


def _mining_plan(row: sqlite3.Row, best: _Rate) -> Msg | None:
    """Describe the support-system mining and local sale selected by the acquisition ranking, with their estimated
    rate and confidence.
    """
    if best.key != "sell_mined_resources" or not row["support"] or not row["best_commodity"]:
        return None
    site = str(row["site_label"] or "")
    if "site_display" in row.keys() and row["site_display"]:
        try:
            fact = json.loads(row["site_display"])
        except (ValueError, TypeError):
            fact = None
        if isinstance(fact, Mapping):
            projected = site_message(fact)
            if projected is not None:
                site = projected
    where: Any = ""
    if row["best_method"] == "planetary":
        where = Msg(RHINO_SITE_WORDS, site) if site else Msg(RHINO_WORDS)
    elif site:
        where = Msg(SITE_WORDS, site)
    station = Msg(AT_STATION_WORDS, row["best_station"]) if row["best_station"] else ""
    confidence = Msg(CONFIDENCE_WORDS, row["score_confidence"]) if row["score_confidence"] else ""
    commodity = Term("commodity", str(row["best_commodity"]))
    return Msg(MINING_PLAN_WORDS, commodity, row["support"], where, station, Num(best.per_hour), confidence)


def _is_crime(rules: GameRules, rate: _Rate, card: Card) -> bool:
    """L'activité de ce rythme est-elle un crime pour le type de cible de la carte ?"""
    activity = rules.activities.get(rate.key or "")
    return activity is not None and activity.is_crime(card.effort_activity)


def section_title(key: str, faction: str | None, translate: Any = _same) -> str:
    """Le titre d'une section dans la langue voulue, « {faction} » pris par le nom de la faction suivie."""
    title = SECTION_TITLES.get(key)
    if title is None:
        return key
    return str(translate(title)).replace("{faction}", faction or "Faction")


def _sections(cards: Sequence[Card], faction: str | None) -> list[dict[str, Any]]:
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    out: list[dict[str, Any]] = []
    for key, _title, horizon in SECTIONS:
        chosen = [card for card in cards if card.section == key]
        if key.startswith("faction") and not faction:
            continue
        if key == "verify_now":
            # la marge restante la plus mince d'abord : la priorité divisée par l'effort renvoyait les plus grosses
            # projections en fin de liste
            chosen.sort(key=lambda c: (not c.pinned, c.margin_cp if c.margin_cp is not None else 1e12))
        else:
            chosen.sort(
                key=lambda c: (
                    not c.pinned,
                    order.get(c.severity, 9),
                    -c.priority,
                    c.distance_ly if c.distance_ly is not None else 1e9,
                )
            )
        out.append(
            {
                "key": key,
                "title": section_title(key, faction),
                "horizon": horizon,
                "cards": [card.as_dict() for card in chosen],
            }
        )
    return out


def _targets(ctx: _Context, cards: Sequence[Card]) -> list[dict[str, Any]]:
    """Tes cibles système, d'escadron d'abord, avec la carte la plus grave qui les concerne, ou leur état ; de cette
    carte, ce que la rangée « Tes cibles » de Maintenant montre : sa clé, le reste à faire en points
    et en mérites, sa première consigne, la distance."""
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    rows = sorted(
        (row for row in repo.strategy_targets(ctx.conn) if row["kind"] in repo.SYSTEM_TARGET_KINDS),
        key=lambda row: row["kind"] != "squad",
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        address = int(row["system_address"]) if row["system_address"] is not None else None
        mine = sorted((c for c in cards if c.address == address), key=lambda c: order.get(c.severity, 9))
        system = ctx.systems.get(address or -1)
        status = mine[0].headline if mine else Msg(NOTHING_TO_REPORT)
        worst = mine[0] if mine else None
        out.append(
            {
                "address": address,
                "name": str(row["label"]),
                "kind": str(row["kind"]),
                "severity": worst.severity if worst else "info",
                "status": status,
                "state": system.state if system else None,
                "power": system.power if system else None,
                "card": worst.key if worst else None,
                "need_cp": worst.need_cp if worst else None,
                "need_merits": worst.need_merits if worst else None,
                "action": local_actions(worst)[0] if worst and local_actions(worst) else None,
                "distance_ly": worst.distance_ly if worst else ctx.distance(system.position if system else None),
            }
        )
    return out


def _faction_summary(
    ctx: _Context, systems: Mapping[int, FactionSystem], faction: str, government: str | None, sources: int
) -> dict[str, Any]:
    present = controlled = conflicts = pending_conflicts = retreat = 0
    won = lost = 0
    won_known = lost_known = True
    influences: list[float] = []
    history_days = 0.0
    allegiance: str | None = None
    for system in systems.values():
        mine = next((row for row in system.rows if same_faction(row.faction, faction)), None)
        if mine is None:
            continue
        present += 1
        allegiance = allegiance or mine.allegiance
        if mine.influence is not None:
            influences.append(mine.influence)
        if same_faction(system.controller, faction):
            controlled += 1
        if (
            (system.controller or "").strip()
            and not same_faction(system.controller, faction)
            and mine.influence is not None
            and mine.influence < ctx.rules.strategy.bgs.retreat_warning
        ):
            retreat += 1
        for conflict in system.conflicts:
            detail = conflict_details(conflict, faction)
            if detail is None:
                continue
            status = detail["status"]
            if status == "active":
                conflicts += 1
            elif status == "pending":
                pending_conflicts += 1
            else:
                continue
            ours, theirs = detail["won_days"], detail["lost_days"]
            won_known = won_known and ours is not None
            lost_known = lost_known and theirs is not None
            won += ours if ours is not None else 0
            lost += theirs if theirs is not None else 0
        for runs in system.runs.values():
            if runs:
                history_days = max(history_days, (runs[-1].last - runs[0].first).total_seconds() / 86400.0)
    return {
        "faction": faction,
        "government": government,
        "allegiance": allegiance,
        "present": present,
        "controlled": controlled,
        "conflicts": conflicts,
        "pending_conflicts": pending_conflicts,
        "days_won": won if won_known else None,
        "days_lost": lost if lost_known else None,
        "retreat_risk": retreat,
        "expansion_sources": sources,
        "mean_influence": round(sum(influences) / len(influences), 4) if influences else None,
        "history_days": round(history_days, 1),
    }


# --- pages des synthèses : tableaux triables ----------------------------------------------------------------------

TABLE_KINDS = ("tick", "power", "faction", "targets")
UPPER_STATE = {"Exploited": "Fortified", "Fortified": "Stronghold"}


def _item(text: Any, key: Any = None) -> list[Any]:
    """Une cellule : son texte (un nom, ou un message rendu par qui montre la page) et sa clé de tri ; un nom sans clé
    se trie en minuscules, un message sans clé sur le texte que la fenêtre affiche."""
    if key is None and isinstance(text, str):
        key = text.casefold()
    return [text, key]


def _age_short(hours: float | None) -> Any:
    if hours is None:
        return "?"
    if hours < 1:
        return Msg(MINUTES, f"{max(hours, 0) * 60:.0f}")
    return Msg(HOURS, f"{hours:.0f}") if hours < 48 else Msg(DAYS, f"{hours / 24:.0f}")


def _distance_item(distance: float | None) -> list[Any]:
    return _item(f"{distance:.0f}" if distance is not None else "?", distance if distance is not None else 1e9)


# --- aides d'en-tête ---------------------------------------------------------------------------

# une aide pour chaque colonne de chaque page (`column_help` : rang → message, rendu par qui montre la page). Celles
# que plusieurs pages partagent d'abord
SYSTEM_HELP = N_("Le système. Clic ou Entrée : sa fiche ; Ctrl+C : copier son nom ; « Filtrer » cherche dans ces noms.")
SYSTEM_MARKED_HELP = N_(
    "Le système ; ★ : ta cible d'escadron, ☆ : ta cible perso. Clic ou Entrée : sa fiche ; Ctrl+C : copier son nom ;"
    " « Filtrer » cherche dans ces noms."
)
STATE_HELP = N_("Son état Powerplay au dernier relevé, dans les termes du jeu que tu as choisis.")
HOLDER_HELP = N_("La puissance qui tient le système.")
CONTROLLER_HELP = N_("La faction mineure qui contrôle le système.")
DISTANCE_HELP = N_(
    "La distance en années-lumière depuis {0}, le départ des distances (« Ce que j'évalue » de l'écran Destinations,"
    " sinon ta position)."
)
DISTANCE_BARE_HELP = N_(
    "La distance en années-lumière depuis le départ des distances (« Ce que j'évalue » de l'écran Destinations, sinon"
    " ta position) ; « ? » sans position connue."
)
AGE_HELP = N_("L'âge du dernier relevé Powerplay du système (EDDN ou tes journaux), dont la ligne tire ses chiffres.")
PACE_HELP = N_(
    "La déstabilisation réelle moins le renforcement, en points par heure, mesurés sur la fenêtre « Rythme mesuré"
    " sur » (à défaut, la moyenne du cycle) : c'est ce rythme que la projection au tick prolonge."
)
UNDERMINING_HELP = N_(
    "La déstabilisation du cycle jusqu'au dernier relevé : le compteur du jeu moins l'érosion du tick."
)
EROSION_HELP = N_(
    "Ce que le jeu inscrit d'un bloc au compteur de déstabilisation au tick : ce n'est pas une attaque, et cela"
    " n'entre dans aucun rythme."
)
LAST_TICK_HELP = N_("La variation de son influence au dernier changement relevé, le dernier tick BGS vu.")
WEEK_HELP = N_("La variation de son influence sur sept jours.")
FINDING_HELP = N_("Ce qui se passe : le constat de la carte.")
FIRST_ACTION_HELP = N_(
    "La première consigne de la carte ; toutes sont dans la fiche du système, facette « Quoi faire »."
)
WARNINGS_HELP = N_(
    "Ce qu'il faut savoir avant d'y aller : la règle de la faction suivie, un relevé ancien, {0} connu, une activité"
    " écartée ici ; triés sur leur nombre."
)
EFFORT_HELP = N_(
    "Le temps que demande ce qu'il reste à faire au rythme que le dernier classement des Destinations estime ici"
    " (mérites/h de la meilleure activité), et cette activité ; jamais une activité que la règle de la faction suivie"
    " écarte."
)
SECTION_PRIORITY_HELP = N_(
    "La priorité de la carte, dans sa couleur : Critique, Élevée, Moyenne, Opportunité, Info, triées dans cet ordre,"
    " puis dans l'ordre des cartes."
)
# la page « Au tick »
TICK_HOLDER_HELP = N_("La puissance qui tient le système, ou « inoccupé » pour une acquisition.")
CHANGE_HELP = N_(
    "Ce qui changerait jeudi au rythme actuel. En rouge, tes pertes et tes baisses ; en vert, tes montées, tes"
    " acquisitions et les chutes d'en face ; en jaune, les montées d'en face et les acquisitions d'une autre"
    " puissance. Tri : les tiens d'abord."
)
TODAY_HELP = N_(
    "Sa progression dans la bande de son état au dernier relevé ; une acquisition : la part du seuil atteinte par ta"
    " puissance."
)
TICK_PROGRESS_HELP = N_(
    "Sa progression projetée au tick si le rythme net tient : sous 0 %, le système descend d'un cran ; à 100 %, il"
    " monte. Une acquisition : la part du seuil de ta puissance."
)
# la page « Puissance »
MARGIN_PTS_HELP = N_(
    "Les points de contrôle au-dessus du plancher de son état ; négatifs, le système est sous son plancher et descend"
    " au tick sans renforcement. « au plus » : la progression écrite par le jeu n'en est qu'un majorant."
)
PROGRESS_HELP = N_("Sa position dans la bande de son état : 0 % au plancher, 100 % à l'état suivant.")
WINDOW_UNDERMINING_HELP = N_(
    "La déstabilisation réelle mesurée sur les {0} h qui précèdent le dernier relevé du système."
)
WINDOW_REINFORCEMENT_HELP = N_("Le renforcement mesuré sur les {0} h qui précèdent le dernier relevé du système.")
TICK_MARGIN_HELP = N_("La marge projetée au tick si le rythme net tient ; négative, le système descend d'un cran.")
# la page « Faction »
INFLUENCE_HELP = N_("L'influence de la faction suivie dans le système, au dernier relevé.")
RANK_HELP = N_("« contrôle » quand elle contrôle le système, sinon son rang parmi ses factions.")
GAP_HELP = N_(
    "Influence de la faction suivie moins celle de sa rivale, en points. Un écart positif indique une avance."
)
RIVAL_HELP = N_(
    "Si la faction suivie contrôle le système, sa rivale est la plus influente des autres factions. "
    "Sinon, c’est celle qui contrôle le système. Les deux gouvernements aident à prévoir le type de "
    "conflit."
)
STATES_HELP = N_("Ses états BGS en cours dans le système.")
PENDING_HELP = N_("Ses états BGS en attente.")
CONFLICT_HELP = N_("Son conflit en cours ou en attente dans le système et le score connu en jours gagnés.")
BGS_TICK_HELP = N_(
    "L'heure estimée du tick BGS du système, en UTC, d'après les changements d'influence relevés : rends tes missions"
    " avant le début de la fenêtre."
)
POWERPLAY_HELP = N_("L'état Powerplay du système et la puissance qui le tient.")
# la page « Cibles »
TARGET_SYSTEM_HELP = N_(
    "Le système ciblé. Clic ou Entrée : sa fiche ; Ctrl+C : copier son nom ; « Filtrer » cherche dans ces noms."
)
TARGET_KIND_HELP = N_(
    "★ cible d'escadron, partagée dans les messages Discord Powerplay ; ☆ cible perso, jamais partagée. « Passer en ★"
    " / ☆ » en change la sorte."
)
TARGET_PRIORITY_HELP = N_(
    "La priorité de sa carte la plus grave au tableau de bord, dans sa couleur : Critique, Élevée, Moyenne,"
    " Opportunité, Info, triées dans cet ordre."
)
STATE_POWER_HELP = N_(
    "Son état Powerplay et la puissance qui le tient, au dernier relevé ; « inoccupé » sans puissance."
)
TARGET_FINDING_HELP = N_(
    "Ce qui s'y passe : le constat de chacune de ses cartes au tableau de bord, la plus grave d'abord."
)
LEFT_HELP = N_(
    "Ce qu'il reste à faire sur sa carte la plus grave qui le chiffre : les points de contrôle, et les mérites qu'ils"
    " te demandent ici aujourd'hui."
)
YOU_HELP = N_(
    "Ce que tu as fait dans ce système sur la période du bilan, celle de l'écran Bilan : tes mérites par sorte et les"
    " points qu'ils valent."
)
TARGET_INFLUENCE_HELP = N_(
    "L'influence de la faction suivie dans le système, d'après sa carte BGS au tableau de bord ; sans carte BGS, rien."
)
TARGET_BGS_TICK_HELP = N_(
    "L'heure estimée du tick BGS du système, en UTC, d'après sa carte BGS : rends tes missions avant le début de la"
    " fenêtre."
)
PP_AGE_HELP = N_("L'âge du dernier relevé Powerplay du système (EDDN ou tes journaux).")
TARGETED_ON_HELP = N_("Le jour où tu l'as ciblé, à ton heure.")
# les pages « Tout voir » d'une section
SECTION_MARGIN_HELP = N_(
    "La marge de la carte : les points de contrôle au-dessus du plancher, et la part de la bande qu'ils font."
)
SECTION_AT_TICK_HELP = N_("La marge projetée au tick au rythme mesuré, quand un rythme se mesure.")
LEFT_CP_HELP = N_(
    "Les points de contrôle qu'il reste à faire : à renforcer pour une défense, à déstabiliser pour une attaque."
)
LEFT_MERITS_HELP = N_(
    "Les mêmes points en mérites, au taux que tu gagnes ici aujourd'hui (ton avantage d'escadron et la cible du jour"
    " compris)."
)
RACE_HELP = N_(
    "La course d'acquisition : la part du seuil de chaque puissance, la tienne d'abord ; triée sur la tienne."
)
USEFUL_HELP = N_(
    "Ce que ta puissance doit encore apporter (atteindre le seuil, reprendre la tête, creuser une avance trop mince) :"
    " les points, et les mérites qu'ils te demandent ici aujourd'hui."
)
SECTION_INFLUENCE_HELP = N_("L'influence de la faction suivie dans le système, et son rang.")
SECOND_HELP = N_(
    "La rivale et son influence. Si la faction suivie contrôle le système, la rivale est la plus "
    "influente des autres factions. Sinon, c’est celle qui contrôle le système."
)
SECTION_STATES_HELP = N_("Ses états BGS en cours, puis ceux en attente.")


# les aides qui prennent un argument : le porte-vaisseaux de forteresse dans les termes du client (D222), sans article
# devant ce terme du jeu
HELP_ARGS: dict[str, tuple[Any, ...]] = {WARNINGS_HELP: (Term("item", "stronghold_carrier", inline=True),)}


def _help(text: str | None, distance: Msg) -> Msg:
    """L'aide d'une colonne : son message et ses arguments ; celle de « AL » (None), le départ des distances."""
    return Msg(text, *HELP_ARGS.get(text, ())) if text else distance


def _distance_help(reference: Any) -> Msg:
    """L'aide de la colonne « AL » : d'où partent les distances, nommé quand il est connu."""
    return Msg(DISTANCE_HELP, str(reference)) if reference else Msg(DISTANCE_BARE_HELP)


def _column_help(helps: Sequence[Any]) -> dict[int, Any]:
    """L'aide de chaque en-tête d'une page, par rang de colonne : des messages, que rend qui montre la page."""
    return {index: text for index, text in enumerate(helps) if text is not None}


# la couleur facultative d'une cellule (son quatrième élément, que la fenêtre peint) : la priorité dans celle de sa
# carte, les avertissements dans celle des avertissements
SEVERITY_TONES = {"critique": "danger", "élevée": "warn", "moyenne": "warn", "opportunité": "success", "info": "muted"}


def _severity_item(severity: str | None, key: Any) -> list[Any]:
    """La priorité d'une carte (le mot de sa gravité), triée sur `key`, dans la couleur de sa carte."""
    text = Msg(SEVERITY_LABELS[severity]) if severity in SEVERITY_LABELS else severity or "-"
    return [text, key, None, SEVERITY_TONES.get(str(severity or ""))]


def report_tables(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    now: datetime,
    *,
    radius: float | None,
    include_tick: bool,
    report_targets: Iterable[int],
    controlled_only: bool = False,
    pp_watch: PowerplayWatch | None = None,
    history: PastCycleHistory | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Build the public dashboard and optional tick forecast with their own scopes."""
    if history is None and not include_tick:
        return build(
            conn, rules, prefs, now, report_targets=report_targets, controlled_only=controlled_only, pp_watch=pp_watch
        ), None
    moment = now.astimezone(UTC)
    with repo.fleet_read_snapshot(conn), shared_observations(conn, rules, prefs, moment, history):
        view = build(
            conn,
            rules,
            prefs,
            moment,
            report_targets=report_targets,
            controlled_only=controlled_only,
            pp_watch=pp_watch,
        )
        if not include_tick:
            return view, None
        observations = _observations(conn, rules, prefs, moment)
        tick = _tick_table(replace(observations, prefs=replace(prefs, radius_ly=radius)), pp_watch=pp_watch)
    return view, tick


def table(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    kind: str,
    now: datetime | None = None,
    view: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Page d'une synthèse du tableau de bord : « tick » (ce qui changerait jeudi au rythme actuel), « power » (tous les
    systèmes de ta puissance relevés depuis le tick), « faction » (tous ceux de la faction suivie), « targets » (tes
    cibles), « section:{clé} » (toutes les cartes d'une section). Chaque ligne porte l'adresse de son
    système : un clic ouvre sa fiche."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    if kind.startswith("section:"):
        return section_table(view, kind.split(":", 1)[1])
    if kind == "faction":
        return _faction_table(conn, rules, prefs, moment)
    if kind == "targets":
        return _targets_table(conn, prefs, view, moment)
    ctx = _context(conn, rules, prefs, moment)
    if kind == "power":
        return _power_table(ctx)
    if kind == "tick":
        return _tick_table(ctx)
    raise ValueError(N_("page inconnue : {0}").format(kind))


# --- page d'une section (« Tout voir ») ---------------------------------------------------------

# la sorte d'une section dit ses colonnes : les chiffres Powerplay, la course d'une acquisition, ceux du BGS
SECTION_SORTS = {
    "defend_now": "powerplay",
    "verify_now": "powerplay",
    "attack_now": "powerplay",
    "defend_later": "powerplay",
    "attack_later": "powerplay",
    "acquire_now": "acquisition",
    "faction_now": "bgs",
    "faction_later": "bgs",
}
SECTION_COLUMNS = {
    "powerplay": (
        N_("Système"),
        N_("Priorité"),
        N_("Puissance"),
        N_("État"),
        N_("Constat"),
        N_("Marge"),
        N_("Au tick"),
        N_("Reste (PC)"),
        N_("≈ mérites"),
        N_("Effort"),
        N_("Première consigne"),
        N_("Avertissements"),
        N_("AL"),
        N_("Relevé"),
    ),
    "acquisition": (
        N_("Système"),
        N_("Priorité"),
        N_("Constat"),
        N_("Course"),
        N_("Utile"),
        N_("Effort"),
        N_("Première consigne"),
        N_("Avertissements"),
        N_("AL"),
        N_("Relevé"),
    ),
    "bgs": (
        N_("Système"),
        N_("Priorité"),
        N_("Constat"),
        N_("Influence"),
        N_("Rivale"),
        N_("Dernier tick"),
        N_("7 jours"),
        N_("États"),
        N_("Première consigne"),
        N_("Avertissements"),
        N_("AL"),
        N_("Relevé"),
    ),
}
SECTION_NUMERIC = {"powerplay": [5, 6, 7, 8, 12], "acquisition": [8], "bgs": [3, 5, 6, 10]}
# l'aide de chaque colonne, par sorte ; « AL » se dit à part, avec le départ des distances
SECTION_HELP = {
    "powerplay": (
        SYSTEM_MARKED_HELP,
        SECTION_PRIORITY_HELP,
        HOLDER_HELP,
        STATE_HELP,
        FINDING_HELP,
        SECTION_MARGIN_HELP,
        SECTION_AT_TICK_HELP,
        LEFT_CP_HELP,
        LEFT_MERITS_HELP,
        EFFORT_HELP,
        FIRST_ACTION_HELP,
        WARNINGS_HELP,
        None,
        AGE_HELP,
    ),
    "acquisition": (
        SYSTEM_MARKED_HELP,
        SECTION_PRIORITY_HELP,
        FINDING_HELP,
        RACE_HELP,
        USEFUL_HELP,
        EFFORT_HELP,
        FIRST_ACTION_HELP,
        WARNINGS_HELP,
        None,
        AGE_HELP,
    ),
    "bgs": (
        SYSTEM_MARKED_HELP,
        SECTION_PRIORITY_HELP,
        FINDING_HELP,
        SECTION_INFLUENCE_HELP,
        SECOND_HELP,
        LAST_TICK_HELP,
        WEEK_HELP,
        SECTION_STATES_HELP,
        FIRST_ACTION_HELP,
        WARNINGS_HELP,
        None,
        AGE_HELP,
    ),
}
SECTION_SUBTITLE_WORDS = Nn_(
    "{0} système, dans l'ordre des cartes : tes cibles d'abord, puis la plus grave ; un clic ouvre sa fiche.",
    "{0} systèmes, dans l'ordre des cartes : tes cibles d'abord, puis la plus grave ; un clic ouvre sa fiche.",
)


def _metric_item(card: Mapping[str, Any], *keys: str) -> list[Any]:
    """La cellule d'un chiffre de la carte (le premier de `keys` qu'elle a), triée sur sa valeur nue."""
    raw = card.get("raw") or {}
    for metric in card.get("metrics") or []:
        key, _label, value = metric
        if key in keys:
            number = raw.get(key)
            return _item(value, float(number) if isinstance(number, int | float) else None)
    return _item("-", None)


def _race_item(card: Mapping[str, Any]) -> list[Any]:
    """La course d'une acquisition : chaque puissance et sa progression, la tienne d'abord."""
    parts = [Join((label, value), " ") for key, label, value in card.get("metrics") or [] if key == "race"]
    number = (card.get("raw") or {}).get("race")
    return _item(Join(parts, SEMICOLON) if parts else "-", float(number) if isinstance(number, int | float) else None)


def _warnings_item(card: Mapping[str, Any]) -> list[Any]:
    """Les avertissements d'une carte en une cellule, comme la carte les montre : la juridiction de
    la faction suivie, puis les raisons qui avertissent, chacune marquée ⚠ ; triée sur leur nombre."""
    if card.get("jurisdiction"):
        warnings: list[Any] = [jurisdiction_msg(str(card["jurisdiction"]), card.get("power"))]
    else:
        warnings = list(card.get("warnings") or [])
    warnings += [Join((WARNING_SIGN, reason.text), " ") for reason in split_reasons(card)[0]]
    return _item(Join(warnings, SEMICOLON) if warnings else "-", len(warnings))


def _number_item(value: Any) -> list[Any]:
    return _item(Num(value) if isinstance(value, int | float) else "-", float(value) if value is not None else None)


def section_table(view: Mapping[str, Any] | None, key: str) -> dict[str, Any]:
    """Toutes les cartes d'une section du dernier tableau de bord, en tableau (plus de plafond de 60) : les colonnes de
    sa sorte, triées sur les valeurs nues (`Card.raw`) ; l'ordre de départ est celui des cartes."""
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    sort = SECTION_SORTS.get(key, "powerplay")
    section = next((s for s in (view or {}).get("sections") or [] if s.get("key") == key), None)
    cards = list((section or {}).get("cards") or [])
    rows: list[dict[str, Any]] = []
    for rank, card in enumerate(cards):
        name = str(card["name"])
        severity = str(card.get("severity") or "")
        actions = local_actions(card)
        head = [
            _item(target_mark(card.get("target")) + name, name.casefold()),
            _severity_item(severity, order.get(severity, 9) * 1000 + rank),
        ]
        consigne = _item(actions[0] if actions else "-")
        tail = [
            consigne,
            _warnings_item(card),
            _distance_item(card.get("distance_ly")),
            _item(_age_short(card.get("age_hours")), card.get("age_hours")),
        ]
        if sort == "powerplay":
            middle = [
                _item(card.get("power") or "-"),
                _item(_state(card.get("state")) if card.get("state") else "-"),
                _item(card["headline"]),
                _metric_item(card, "margin"),
                _metric_item(card, "at_tick"),
                _number_item(card.get("need_cp")),
                _number_item(card.get("need_merits")),
                _metric_item(card, "effort"),
            ]
        elif sort == "acquisition":
            middle = [
                _item(card["headline"]),
                _race_item(card),
                _metric_item(card, "useful"),
                _metric_item(card, "effort"),
            ]
        else:
            middle = [
                _item(card["headline"]),
                _metric_item(card, "influence"),
                _metric_item(card, "second", "controller"),
                _metric_item(card, "last_tick"),
                _metric_item(card, "week"),
                _metric_item(card, "states"),
            ]
        rows.append({"address": int(card["address"]), "key": str(card.get("key")), "cells": head + middle + tail})
    title = SECTION_TITLES.get(key, key)
    distance = _distance_help((view or {}).get("reference"))
    return {
        "kind": f"section:{key}",
        "title": Msg(title, faction=(view or {}).get("faction") or "Faction") if "{faction}" in title else Msg(title),
        "subtitle": Plural(*SECTION_SUBTITLE_WORDS, len(cards), len(cards)),
        "columns": [Msg(text) for text in SECTION_COLUMNS[sort]],
        "column_help": _column_help([_help(text, distance) for text in SECTION_HELP[sort]]),
        "numeric": SECTION_NUMERIC[sort],
        "rows": rows,
    }


PACE_WORDS = {True: N_("{0} pts/h de déstabilisation"), False: N_("{0} pts/h de renforcement")}
POWER_TITLE_WORDS = N_("Systèmes {0}")
POWER_SUBTITLE_WORDS = N_(
    "{0}. {1} systèmes relevés depuis le tick, la projection au tick la plus basse d'abord ; {2} sans relevé ce cycle"
    " (angles morts). Déstabilisation et renforcement mesurés sur les {3} h qui précèdent le dernier relevé de chaque"
    " système (à défaut, moyenne du cycle) ; la déstabilisation est la déstabilisation réelle : le compteur du jeu"
    " moins l'érosion du tick, inscrite d'un bloc au tick et montrée à part."
)
WINDOW_UNDERMINING_WORDS = N_("Déstabilisation {0} h")
WINDOW_REINFORCEMENT_WORDS = N_("Renforcement {0} h")
POWER_COLUMNS = (
    N_("Système"),
    N_("État"),
    N_("Marge (pts)"),
    N_("Progression"),
    WINDOW_UNDERMINING_WORDS,
    WINDOW_REINFORCEMENT_WORDS,
    N_("Rythme net"),
    N_("Au tick (pts)"),
    N_("Déstabilisation réelle (cycle)"),
    N_("Érosion du tick"),
    N_("Relevé"),
    N_("AL"),
    N_("Faction"),
)
# ce qui changerait au tick : sa clé (`change_key` de la ligne, que les rapports Discord lisent), son texte
CHANGE_WORDS = {
    "lost": N_("redevient inoccupé"),
    "down": N_("descend en {0}"),
    "up": N_("monte en {0}"),
    "acquired": N_("acquis par {0}"),
}
OF_THRESHOLD_WORDS = N_("{0} du seuil")
TICK_TITLE_WORDS = N_("Au tick du {0} à 07:00 UTC, si rien ne change")
TICK_SUBTITLE_WORDS = N_(
    "Tes systèmes qui descendraient ou monteraient d'un cran, ceux d'en face à ta portée qui tomberaient, et les"
    " acquisitions acquises au plus haut score. Rythme : la déstabilisation réelle, érosion du tick retirée, moins le"
    " renforcement, {0}. Une projection, pas une prévision : une attaque vient par poussées."
)
TICK_COLUMNS = (
    N_("Système"),
    N_("Puissance"),
    N_("État"),
    N_("Changement"),
    N_("Aujourd'hui"),
    N_("Au tick"),
    N_("Rythme net"),
    N_("Déstabilisation réelle"),
    N_("Érosion du tick"),
    N_("Relevé"),
    N_("AL"),
)


def change_msg(row: Mapping[str, Any]) -> Any:
    """Le changement d'une ligne de la page « Au tick », lu de ses clés (`change_key`, `to_state`, `leader`) : la page
    et le rapport Powerplay le disent chacun dans sa langue."""
    key = row.get("change_key")
    if key == "lost":
        return Msg(CHANGE_WORDS["lost"])
    if key in ("down", "up"):
        return Msg(CHANGE_WORDS[str(key)], _state(row.get("to_state")))
    if key == "acquired":
        return Msg(CHANGE_WORDS["acquired"], row.get("leader") or "?")
    return str(row.get("change") or "")


def _pace_item(value: Reading) -> list[Any]:
    if not value.can_compare:
        return _item(Msg(INCOMPLETE_WORDS if value.incomplete else NO_BASIS_WORDS), 0.0)
    if value.pace is None:
        return _item("-", 0.0)
    return _item(Msg(PACE_WORDS[value.pace > 0], Num(abs(value.pace))), value.pace)


def _amount_item(value: float | None) -> list[Any]:
    return _item(Num(value), value) if value is not None else _item("-", -1.0)


def _power_table(ctx: _Context) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    blind = 0
    wide = {"below_floor": 0, "falling": 0}  # toute la puissance, hors rayon : les mêmes totaux que la tuile
    for system in ctx.systems.values():
        if system.power != ctx.prefs.power or system.state not in CONTROLLED_STATES:
            continue
        if ctx.rules.hq_power(system.name) == system.power:
            continue
        value = reading(ctx, system)
        if value is not None and value.current:
            fall = _fall(ctx.rules, system, value)
            if fall == "below":
                wide["below_floor"] += 1
            elif fall == "falling":
                wide["falling"] += 1
        if not ctx.in_reach(system.position, system.address):
            continue
        if value is None or not value.current:
            blind += 1
            continue
        rows.append(
            {
                "address": system.address,
                "cells": [
                    _item(target_mark(target_kind(ctx.prefs, system.address)) + system.name),
                    _item(_state(system.state), CONTROLLED_STATES.index(str(system.state))),
                    _item(_most(value, Signed(value.margin)), value.margin),
                    _item(_most(value, Pct(system.progress)), system.progress),
                    _item(
                        Num(value.window_undermining) if value.window_undermining is not None else "-",
                        value.window_undermining or 0.0,
                    ),
                    _item(
                        Num(value.window_reinforcement) if value.window_reinforcement is not None else "-",
                        value.window_reinforcement or 0.0,
                    ),
                    _pace_item(value),
                    # Sort missing forecasts at the ends, keeping known floor breaches first.
                    _item(_most(value, Signed(value.projected)), value.projected)
                    if value.can_compare
                    else _item("-", -sys.float_info.max if value.margin < 0 else sys.float_info.max),
                    _amount_item(value.undermining),
                    _amount_item(value.erosion),
                    _item(_age_short(value.age_hours), value.age_hours),
                    _distance_item(ctx.distance(system.position)),
                    _item(system.faction or "?"),
                ],
            }
        )
    rows.sort(key=lambda row: row["cells"][7][1])  # la projection au tick la plus basse d'abord
    window = ctx.prefs.window_hours
    columns: list[Any] = [Msg(text) for text in POWER_COLUMNS]
    columns[4], columns[5] = Msg(WINDOW_UNDERMINING_WORDS, window), Msg(WINDOW_REINFORCEMENT_WORDS, window)
    helps = [
        Msg(SYSTEM_MARKED_HELP),
        Msg(STATE_HELP),
        Msg(MARGIN_PTS_HELP),
        Msg(PROGRESS_HELP),
        Msg(WINDOW_UNDERMINING_HELP, window),
        Msg(WINDOW_REINFORCEMENT_HELP, window),
        Msg(PACE_HELP),
        Msg(TICK_MARGIN_HELP),
        Msg(UNDERMINING_HELP),
        Msg(EROSION_HELP),
        Msg(AGE_HELP),
        _distance_help(ctx.prefs.reference_name),
        Msg(CONTROLLER_HELP),
    ]
    return {
        "kind": "power",
        "title": Msg(POWER_TITLE_WORDS, Of(ctx.prefs.power)),
        "subtitle": Msg(POWER_SUBTITLE_WORDS, Cap(power_wide_msg(wide)), len(rows), blind, window),
        "columns": columns,
        "column_help": _column_help(helps),
        "numeric": [2, 3, 4, 5, 7, 8, 9, 11],
        "rows": rows,
    }


def _tick_table(ctx: _Context, *, pp_watch: PowerplayWatch | None = None) -> dict[str, Any]:
    """Ce qui changerait d'état jeudi si les rythmes de la fenêtre tenaient jusqu'au tick. Chaque ligne porte les clés
    de son changement (`change_key` : « lost », « down », « up », « acquired » ; `to_state`, `leader`), sa puissance et
    son état (`power`, `state_key`) : le rapport Powerplay les lit, jamais le texte de la page."""
    prefs = ctx.prefs
    my_range = _my_range(ctx)
    rows: list[dict[str, Any]] = []
    sources = {"window": 0, "cycle": 0}  # d'où vient le rythme de chaque ligne projetée
    for system in ctx.systems.values():
        if pp_watch is not None and not pp_watch.includes(ctx, system):
            continue
        if not ctx.in_reach(system.position, system.address):
            continue
        mine = system.power == prefs.power
        codes: dict[str, Any] = {}
        order = 9
        undermining = erosion = _item("-", -1.0)
        if system.power and system.state in CONTROLLED_STATES:
            if ctx.rules.hq_power(system.name) == system.power:
                continue
            front = system.address in my_range or system.power in prefs.target_powers
            if not mine and not front and system.address not in prefs.target_systems:
                continue
            value = reading(ctx, system)
            if value is None or not value.current:
                continue
            end = value.projected / value.band
            if end < 0:
                lower = LOWER_STATE[str(system.state)]
                codes = {"change_key": "lost"} if lower == "Unoccupied" else {"change_key": "down", "to_state": lower}
                order = 0 if mine else 2
            elif end >= 1 and system.state in UPPER_STATE:
                codes = {"change_key": "up", "to_state": UPPER_STATE[str(system.state)]}
                order = 1 if mine else 3
            else:
                continue
            today = _most(value, Pct(system.progress))
            after = _most(value, Pct(end)) if value.can_compare else "-"
            pace, age = _pace_item(value), value.age_hours
            undermining, erosion = _amount_item(value.undermining), _amount_item(value.erosion)
            if value.pace is not None:
                sources["cycle" if value.pace_source == "cycle" else "window"] += 1
        elif system.power is None and prefs.power in system.conflict and system.cycle == ctx.cycle:
            leader, best = max(system.conflict.items(), key=lambda item: item[1])
            if best < 1.0:
                continue
            codes = {"change_key": "acquired", "leader": leader}
            order = 4 if leader == prefs.power else 5
            today = after = Msg(OF_THRESHOLD_WORDS, Pct(system.conflict[prefs.power], 0))
            pace = _item("-", 0.0)
            age = (ctx.now - system.observed_at).total_seconds() / 3600.0 if system.observed_at else None
        else:
            continue
        change = change_msg(codes)
        rows.append(
            {
                "address": system.address,
                "state_key": system.state,
                "power": system.power,
                "order": order,
                **codes,
                "cells": [
                    _item(system.name),
                    _item(system.power or Msg(UNOCCUPIED_WORDS)),
                    _item(_state(system.state)),
                    _item(change, (order, str(change))),
                    _item(today),
                    _item(after),
                    pace,
                    undermining,
                    erosion,
                    _item(_age_short(age), age if age is not None else 1e9),
                    _distance_item(ctx.distance(system.position)),
                ],
            }
        )
    rows.sort(key=lambda row: (row["cells"][3][1], row["cells"][10][1]))
    helps = [
        Msg(SYSTEM_HELP),
        Msg(TICK_HOLDER_HELP),
        Msg(STATE_HELP),
        Msg(CHANGE_HELP),
        Msg(TODAY_HELP),
        Msg(TICK_PROGRESS_HELP),
        Msg(PACE_HELP),
        Msg(UNDERMINING_HELP),
        Msg(EROSION_HELP),
        Msg(AGE_HELP),
        _distance_help(prefs.reference_name),
    ]
    return {
        "kind": "tick",
        "title": Msg(TICK_TITLE_WORDS, Day(ctx.tick)),
        "subtitle": Msg(TICK_SUBTITLE_WORDS, _pace_sources(sources, prefs.window_hours)),
        "columns": [Msg(text) for text in TICK_COLUMNS],
        "column_help": _column_help(helps),
        "numeric": [4, 5, 7, 8, 10],
        "rows": rows,
    }


PACE_BOTH_WORDS = Nn_(
    "mesuré sur les {0} h qui précèdent le dernier relevé pour {1} système(s), moyenne du cycle depuis le tick pour {2}"
    " (relevé à moins de {0} h du tick)",
    "mesuré sur les {0} h qui précèdent le dernier relevé pour {1} système(s), moyenne du cycle depuis le tick pour {2}"
    " (relevé à moins de {0} h du tick)",
)
PACE_CYCLE_WORDS = N_("moyenne du cycle depuis le tick : relevés à moins de {0} h du tick")
PACE_WINDOW_WORDS = N_("mesuré sur les {0} h qui précèdent le dernier relevé de chaque système")
PACE_ANY_WORDS = N_(
    "mesuré sur les {0} h qui précèdent le dernier relevé de chaque système, à défaut moyenne du cycle depuis le tick"
)


def _pace_sources(sources: Mapping[str, int], window_hours: int) -> Msg:
    """D'où vient le rythme d'une page : la fenêtre, qui finit au dernier relevé de chaque système, ou la moyenne du
    cycle quand ce relevé suit le tick de moins que la fenêtre (elle remonte alors jusqu'au tick)."""
    window, cycle = sources.get("window", 0), sources.get("cycle", 0)
    if window and cycle:
        return Plural(*PACE_BOTH_WORDS, window, window_hours, window, cycle)
    if cycle:
        return Msg(PACE_CYCLE_WORDS, window_hours)
    if window:
        return Msg(PACE_WINDOW_WORDS, window_hours)
    return Msg(PACE_ANY_WORDS, window_hours)


SCORE_WORDS = N_("{0} {1}–{2} contre {3}")
SCORE_UNKNOWN_WORDS = N_("{0} (score inconnu)")


def faction_rows(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    now: datetime | None = None,
    *,
    controlled_only: bool = False,
) -> list[dict[str, Any]]:
    """Return local and targeted systems with rank, signed influence gap, trends, states, conflict and tick.

    Show the most fragile controlled systems first, then the smallest gaps to the controlling faction."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    faction = prefs.faction
    if not faction:
        return []
    systems = _faction_systems(
        conn,
        faction,
        moment,
        rules.strategy.bgs.history_days,
        tick_days=rules.strategy.bgs.tick_history_days,
        controlled_only=controlled_only,
    )
    rows: list[dict[str, Any]] = []
    for system in systems.values():
        standing = _standing(system, faction, moment)
        if standing is None:
            continue
        distance = (
            math.dist(system.position, prefs.reference) if system.position and prefs.reference is not None else None
        )
        if prefs.radius_ly is not None and distance is not None and distance > prefs.radius_ly:
            if system.address not in prefs.target_systems:
                continue
        rival = standing.second if standing.controlling else standing.controller
        conflict: Msg | None = None
        for entry in system.conflicts:
            detail = conflict_details(entry, faction)
            if detail is None:
                continue
            won = detail["won_days"]
            lost = detail["lost_days"]
            opponent = detail["rival"]
            war = detail["war_type"]
            kind = _war(war) if war else Msg(CONFLICT_WORDS)
            conflict = Msg(
                SCORE_WORDS,
                kind,
                won if won is not None else Msg(N_("inconnu")),
                lost if lost is not None else Msg(N_("inconnu")),
                opponent,
            )
        displayed = standing.mine
        if conflict is None:
            displayed = _unpaired_states(system, standing.mine)
            if displayed is not standing.mine:
                conflict = Msg(UNCONFIRMED_PHASE)
            else:
                ongoing = [s for s in CONFLICT_STATES if s in displayed.active or s in displayed.pending]
                if ongoing:
                    conflict = Msg(SCORE_UNKNOWN_WORDS, _war(ongoing[0]))
        rows.append(
            {
                "address": system.address,
                "name": system.name,
                "influence": standing.mine.influence,
                "controlling": standing.controlling,
                "rank": standing.rank,
                "gap": standing.gap,
                "rival": rival.faction if rival is not None else None,
                "rival_label": _who(rival) if rival is not None else None,
                "rival_allegiance": rival.allegiance if rival is not None else None,
                "rival_government": rival.government if rival is not None else None,
                "delta_tick": standing.delta_tick,
                "delta_week": standing.delta_week,
                "active": list(displayed.active),
                "pending": list(displayed.pending),
                "conflict": conflict,
                "tick": tick_estimate(system),
                "power": system.power,
                "pp_state": system.pp_state,
                "distance_ly": distance,
                "pinned": system.address in prefs.target_systems,
                "target": target_kind(prefs, system.address),
            }
        )
    rows.sort(key=lambda row: (not row["controlling"], abs(row["gap"]) if row["gap"] is not None else 1.0))
    return rows


# « Écart » en deux colonnes : l'écart en points d'influence, triable sur son nombre, et la rivale
FACTION_GAP_LABEL = N_("Écart (pt infl.)")
FACTION_COLUMNS = (
    N_("Système"),
    N_("Influence"),
    N_("Rang"),
    FACTION_GAP_LABEL,
    N_("Rivale"),
    N_("Dernier tick"),
    N_("7 jours"),
    N_("États"),
    N_("En attente"),
    N_("Conflit"),
    N_("Tick BGS"),
    N_("Powerplay"),
    N_("AL"),
)
FACTION_HELP = (
    SYSTEM_MARKED_HELP,
    INFLUENCE_HELP,
    RANK_HELP,
    GAP_HELP,
    RIVAL_HELP,
    LAST_TICK_HELP,
    WEEK_HELP,
    STATES_HELP,
    PENDING_HELP,
    CONFLICT_HELP,
    BGS_TICK_HELP,
    POWERPLAY_HELP,
    None,  # « AL » : avec le départ des distances
)
NO_FACTION_TITLE = N_("Faction")
NO_FACTION_WORDS = N_("aucune faction suivie")
FACTION_SUBTITLE_WORDS = N_(
    "Présente dans {0} systèmes, en contrôle dans {1} : ses contrôles les plus minces d'abord, puis les systèmes où"
    " elle est la plus proche du contrôleur. Écart en points d'influence."
)


def _faction_table(conn: sqlite3.Connection, rules: GameRules, prefs: Prefs, now: datetime) -> dict[str, Any]:
    faction = prefs.faction
    columns = [Msg(text) for text in FACTION_COLUMNS]
    distance = _distance_help(prefs.reference_name)
    helps = _column_help([_help(text, distance) for text in FACTION_HELP])
    if not faction:
        return {
            "kind": "faction",
            "title": Msg(NO_FACTION_TITLE),
            "subtitle": Msg(NO_FACTION_WORDS),
            "columns": columns,
            "column_help": helps,
            "numeric": [],
            "rows": [],
        }
    rows: list[dict[str, Any]] = []
    controlled = 0
    for entry in faction_rows(conn, rules, prefs, now):
        gap, controlling = entry["gap"], entry["controlling"]
        delta_tick, delta_week, tick = entry["delta_tick"], entry["delta_week"], entry["tick"]
        controlled += int(bool(controlling))
        rows.append(
            {
                "address": entry["address"],
                "cells": [
                    _item(target_mark(entry["target"]) + entry["name"]),
                    _item(Pct(entry["influence"]), entry["influence"]),
                    _item(
                        Msg(CONTROL_WORDS) if controlling else Ordinal(entry["rank"]),
                        0 if controlling else entry["rank"],
                    ),
                    _item(Pts(gap) if gap is not None and entry["rival"] is not None else "-", gap),
                    _item(
                        entry["rival_label"] if entry["rival"] is not None else "-",
                        str(entry["rival"]).casefold() if entry["rival"] is not None else None,
                    ),
                    _item(
                        Pts(delta_tick) if delta_tick is not None else "-",
                        delta_tick if delta_tick is not None else 0.0,
                    ),
                    _item(
                        Pts(delta_week) if delta_week is not None else "-",
                        delta_week if delta_week is not None else 0.0,
                    ),
                    _item(States(entry["active"])),
                    _item(States(entry["pending"]) if entry["pending"] else "-"),
                    _item(entry["conflict"] or "-"),
                    _item(
                        "{} – {} UTC".format(*tick_bounds(tick)) if tick else "-",
                        tick_bounds(tick)[0] if tick else "99",
                    ),
                    _item(Join((_state(entry["pp_state"]), entry["power"]), " ") if entry["power"] else "-"),
                    _distance_item(entry["distance_ly"]),
                ],
            }
        )
    return {
        "kind": "faction",
        "title": f"{faction}",
        "subtitle": Msg(FACTION_SUBTITLE_WORDS, len(rows), controlled),
        "columns": columns,
        "column_help": helps,
        "numeric": [1, 3, 5, 6, 12],
        "rows": rows,
    }


# --- alertes d'approche (D154) -----------------------------------------------------------------------------------


def approaches(
    conn: sqlite3.Connection,
    rules: GameRules,
    faction: str | None,
    now: datetime | None = None,
    *,
    gap: float,
    trend_days: float,
    where: str = "lead",
) -> list[dict[str, Any]]:
    """Find rivals closing the influence gap in the BGS bot's chosen territory.

    A rival must have been behind at the beginning of the observed period.
    A rival passing the controller in influence is the highest alert level.
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    if not faction:
        return []
    bgs = rules.strategy.bgs
    systems = _faction_systems(
        conn,
        faction,
        moment,
        max(bgs.history_days, int(math.ceil(trend_days)) + 1),
        tick_days=bgs.tick_history_days,
        controlled_only=where == "controlled",
    )
    government = _faction_government(systems, faction)
    out: list[dict[str, Any]] = []
    for system in systems.values():
        standing = _standing(system, faction, moment)
        if standing is None or not standing.runs:
            continue
        ours = standing.mine.influence or 0.0
        if where == "lead" and not standing.controlling and standing.rank != 1:
            continue
        if where == "all" and ours < bgs.conflict_floor - EPSILON:
            continue
        table: list[dict[str, Any]] | None = None
        for rival in standing.others:
            theirs = rival.influence or 0.0
            now_gap = ours - theirs
            if now_gap >= gap - EPSILON:
                continue
            rival_runs = next((runs for name, runs in system.runs.items() if same_faction(name, rival.faction)), [])
            if not rival_runs:
                continue
            start = max(moment - timedelta(days=trend_days), standing.runs[0].first, rival_runs[0].first)
            hours = (moment - start).total_seconds() / 3600.0
            if hours < bgs.approach_min_hours - EPSILON:
                continue
            ours_then, theirs_then = influence_at(standing.runs, start), influence_at(rival_runs, start)
            if ours_then is None or theirs_then is None or ours_then - theirs_then <= EPSILON:
                continue  # elle était déjà devant, ou à égalité : elle ne se rapproche pas
            closing = (ours_then - theirs_then) - now_gap
            if closing < bgs.approach_min_closing - EPSILON:
                continue
            per_day = closing / (hours / 24.0)
            if table is None:
                table = []
                for row in sorted(system.rows, key=lambda r: -(r.influence or 0.0)):
                    changes = influence_changes(system.runs.get(row.faction, []))
                    table.append(
                        {
                            "faction": row.faction,
                            "allegiance": row.allegiance,
                            "influence": row.influence,
                            "delta_tick": (changes[-1][3] - changes[-1][2]) if changes else None,
                            "followed": same_faction(row.faction, faction),
                        }
                    )
            tick = tick_estimate(system)
            out.append(
                {
                    "key": f"{system.address}:{faction_key(rival.faction)}",
                    "address": system.address,
                    "name": system.name,
                    "faction": faction,
                    "influence": ours,
                    "controlling": standing.controlling,
                    "rank": standing.rank,
                    "rival": rival.faction,
                    "rival_label": _who(rival),
                    "rival_allegiance": rival.allegiance,
                    "rival_government": rival.government,
                    "rival_influence": theirs,
                    "gap": now_gap,
                    "gap_before": ours_then - theirs_then,
                    "closing": closing,
                    "change": ours - ours_then,  # la faction suivie sur la période
                    "rival_change": theirs - theirs_then,
                    "days": hours / 24.0,
                    "per_day": per_day,
                    "eta_days": now_gap / per_day if now_gap > EPSILON and per_day > EPSILON else None,
                    "level": 3 if now_gap <= EPSILON else 2 if now_gap < bgs.margin_alert - EPSILON else 1,
                    "conflict": _conflict_forecast(system, standing.mine, rival, government, bgs),
                    "bgs_tick": tick[0] if tick else None,
                    "bgs_tick_margin": round(tick[1], 2) if tick else None,
                    "observed_at": max((row.observed_at for row in system.rows if row.observed_at), default=None),
                    "factions": table,
                }
            )
    out.sort(key=lambda entry: (-entry["level"], entry["gap"], entry["name"]))
    return out


TARGET_KIND_WORDS = {"squad": N_("d'escadron"), "perso": N_("perso")}
TARGETS_TITLE = N_("Cibles")
# la page la plus utile au chef d'escadron : « Gravité » devient « Priorité », en couleur ; la carte
# la plus grave dit le reste à faire, la carte BGS l'influence et le tick ; « Toi » se remplit dans la fenêtre, du
# bilan de la tuile Bilan (la période du bilan), qu'elle a déjà
YOU_COLUMN_WORDS = N_("Toi")
TARGETS_COLUMNS = (
    N_("Système"),
    N_("Sorte"),
    N_("Priorité"),
    N_("État et puissance"),
    N_("Faction"),
    N_("Constat"),
    N_("Reste à faire"),
    YOU_COLUMN_WORDS,
    N_("Influence"),
    N_("Tick BGS"),
    N_("AL"),
    N_("Âge PP"),
    N_("Ciblé le"),
)
TARGETS_HELP = (
    TARGET_SYSTEM_HELP,
    TARGET_KIND_HELP,
    TARGET_PRIORITY_HELP,
    STATE_POWER_HELP,
    CONTROLLER_HELP,
    TARGET_FINDING_HELP,
    LEFT_HELP,
    YOU_HELP,
    TARGET_INFLUENCE_HELP,
    TARGET_BGS_TICK_HELP,
    None,  # « AL » : avec le départ des distances
    PP_AGE_HELP,
    TARGETED_ON_HELP,
)
TARGETS_NUMERIC = [6, 8, 10]
TARGETS_SUBTITLE_WORDS = N_(
    "{0} cible(s) d'escadron ★, partagées dans les messages Discord Powerplay ; {1} cible(s) perso ☆, jamais"
    " partagées ; adversaires suivis : {2}. « Retirer » et « Passer en ★ / ☆ » changent la cible choisie, le clic"
    " droit aussi. La {3} n'est pas de celles-là : ta puissance la désigne chaque jour dans le jeu, et tu la relèves"
    " dans la fiche d'un système."
)
# aucun adversaire coché : tous, le mot de la puce du périmètre (« aucune » disait le contraire)
EVERY_RIVAL_WORDS = N_("tous")


class _Focus(Arg):
    """« ⌖ cible Powerplay d'Arissa Lavigny-Duval », dans la langue de qui montre la page."""

    __slots__ = ("power",)

    def __init__(self, power: str | None) -> None:
        self.power = power

    def render(self, lang: Lang, code: str) -> str:
        return focus_name(self.power, lang, mark=True)


def _holder_item(row: sqlite3.Row | None) -> list[Any]:
    """« État et puissance » d'une cible : « Exploité · Li Yong-Rui » ; « inoccupé » d'un système relevé sans
    puissance ; « ? » sans relevé. Triée sur la puissance, puis l'état."""
    if row is None or (row["powerplay_state"] is None and row["pp_observed_at"] is None):
        return _item("?", None)
    power = canonical_power(row["controlling_power"])
    state = row["powerplay_state"]
    rank = CONTROLLED_STATES.index(state) if state in CONTROLLED_STATES else -1
    if not power:
        return _item(Msg(UNOCCUPIED_WORDS), ("", rank))
    return _item(Join((_state(state), power), " · "), (power.casefold(), rank))


def _left_item(card: Mapping[str, Any] | None) -> list[Any]:
    """« Reste à faire » : les points de contrôle de la carte et leur équivalent en mérites, triés sur les points."""
    if card is None:
        return _item("-", None)
    need, merits = card.get("need_cp"), card.get("need_merits")
    text = Msg(NEED_WORDS, Num(need), Num(merits)) if merits else Num(need)
    return _item(text, float(need))


def _bgs_tick_item(card: Mapping[str, Any] | None) -> list[Any]:
    """« Tick BGS » d'après la carte BGS du système : sa fenêtre en UTC (« 13:30 – 14:30 UTC »), triée sur son début."""
    if card is None or not card.get("bgs_tick"):
        return _item("-", None)
    start, end = tick_bounds((str(card["bgs_tick"]), float(card.get("bgs_tick_margin") or 0.0)))
    return _item(f"{start} – {end} UTC", start)


def _targets_table(
    conn: sqlite3.Connection, prefs: Prefs, view: Mapping[str, Any] | None, now: datetime
) -> dict[str, Any]:
    """La page « Cibles » : tes cibles système, d'escadron d'abord, chacune avec ce que le dernier tableau de bord en
    sait (la priorité et le constat de ses cartes, le reste à faire de la plus grave qui le chiffre, l'influence et le
    tick de sa carte BGS), son état Powerplay et l'âge de son relevé ; « Toi » attend la fenêtre (`you_column`)."""
    order = {severity: index for index, severity in enumerate(SEVERITIES)}
    cards: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for section in (view or {}).get("sections", []):
        for card in section["cards"]:
            cards[int(card["address"])].append(card)
    rows: list[dict[str, Any]] = []
    targets = [row for row in repo.strategy_targets(conn) if row["kind"] in repo.SYSTEM_TARGET_KINDS]
    for target in sorted(targets, key=lambda row: row["kind"] != "squad"):
        address = int(target["system_address"]) if target["system_address"] is not None else None
        if address is None:
            continue
        kind = "squad" if target["kind"] == "squad" else "perso"
        mine = sorted(cards.get(address, []), key=lambda card: order.get(card["severity"], 9))
        system = conn.execute(
            "SELECT x, y, z, controlling_power, powerplay_state, controlling_faction, pp_observed_at FROM systems"
            " WHERE system_address = ?",
            (address,),
        ).fetchone()
        severity = str(mine[0]["severity"]) if mine else None
        needed = next((card for card in mine if card.get("need_cp")), None)
        bgs = next((card for card in mine if card.get("kind") == "bgs"), None)
        position = (
            (float(system["x"]), float(system["y"]), float(system["z"]))
            if system is not None and system["x"] is not None
            else None
        )
        distance = mine[0].get("distance_ly") if mine else None
        if distance is None and position is not None and prefs.reference is not None:
            distance = math.dist(position, prefs.reference)
        observed = _parse(system["pp_observed_at"]) if system is not None else None
        age = (now - observed).total_seconds() / 3600.0 if observed is not None else None
        added = _parse(target["added_at"])
        name = str(target["label"])
        rows.append(
            {
                "address": address,
                "name": name,
                "target": kind,
                "cells": [
                    _item(name, name.casefold()),
                    _item(Join((TARGET_MARKS[kind], Msg(TARGET_KIND_WORDS[kind])), " "), 0 if kind == "squad" else 1),
                    _severity_item(severity, order.get(severity, 9) if severity else 9),
                    _holder_item(system),
                    _item(system["controlling_faction"] or "-" if system is not None else "?"),
                    _item(Join([card["headline"] for card in mine], SEMICOLON) if mine else Msg(NOTHING_TO_REPORT)),
                    _left_item(needed),
                    _item("…", None),  # « Toi » : la fenêtre la remplit
                    _metric_item(bgs, "influence") if bgs is not None else _item("-", None),
                    _bgs_tick_item(bgs),
                    _distance_item(distance),
                    _item(_age_short(age), age if age is not None else 1e9),
                    _item(Date(added), str(target["added_at"] or "")),
                ],
            }
        )
    powers = sorted(prefs.target_powers)
    squad = sum(1 for row in targets if row["kind"] == "squad")
    distance_help = _distance_help(prefs.reference_name)
    return {
        "kind": "targets",
        "title": Msg(TARGETS_TITLE),
        "subtitle": Msg(
            TARGETS_SUBTITLE_WORDS,
            squad,
            len(targets) - squad,
            Join(powers) if powers else Msg(EVERY_RIVAL_WORDS),
            _Focus(prefs.power),
        ),
        "columns": [Msg(text) for text in TARGETS_COLUMNS],
        "column_help": _column_help([_help(text, distance_help) for text in TARGETS_HELP]),
        "numeric": TARGETS_NUMERIC,
        "you_column": TARGETS_COLUMNS.index(YOU_COLUMN_WORDS),
        "rows": rows,
    }


# --- fiche d'un système ------------------------------------------------------------------------------------------


def has_detail(conn: sqlite3.Connection, address: int) -> bool:
    """Le système a-t-il une fiche (`detail`) ? Dès qu'il est dans la table des systèmes : sans elle, la facette
    « Powerplay et BGS » ne garde que les faits Powerplay de la fiche du système."""
    found = conn.execute("SELECT 1 FROM systems WHERE system_address = ?", (int(address),)).fetchone()
    return found is not None


def local_card_view(
    conn: sqlite3.Connection, rules: GameRules, prefs: Prefs, address: int, now: datetime
) -> dict[str, Any]:
    """Build the dashboard faction card for one detail. The detail composes its own current Powerplay card."""
    cards: list[Card] = []
    faction = prefs.faction
    if faction:
        bgs = rules.strategy.bgs
        systems = _faction_systems(
            conn,
            faction,
            now,
            bgs.history_days,
            prefs.target_systems,
            tick_days=bgs.tick_history_days,
            history_address=address,
        )
        system = systems.get(address)
        ctx = _observations(conn, rules, prefs, now, address)
        if system is not None and ctx.in_reach(system.position, address):
            government = _faction_government(systems, faction)
            sources = _expansion_source_count(systems, faction, bgs.expansion_threshold)
            pp = ctx.systems.get(address)
            card = _faction_card(ctx, system, faction, government, sources, {address: reading(ctx, pp) if pp else None})
            if card is not None:
                card.target = target_kind(prefs, address)
                cards.append(card)
    return {"sections": _sections(cards, faction)}


def detail(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    address: int,
    now: datetime | None = None,
    view: Mapping[str, Any] | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    admitted_ranking_run: int | None = None,
) -> dict[str, Any] | None:
    """Describe the system with the existing public detail interface."""
    return _detail_impl(
        conn,
        rules,
        prefs,
        address,
        now,
        view,
        lang=lang,
        terms_code=terms_code,
        admitted_ranking_run=admitted_ranking_run,
    )


def _local_detail_with_rates(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    address: int,
    now: datetime | None,
    view: Mapping[str, Any] | None,
    *,
    lang: Lang,
    terms_code: str,
    admitted_ranking_run: int,
    private_rate_receipts: list[tuple[str, str | None, _Rate, _Rate | None]],
) -> dict[str, Any] | None:
    """Compose only for the local private owner and bind its actual rate choices."""
    return _detail_impl(
        conn,
        rules,
        prefs,
        address,
        now,
        view,
        lang=lang,
        terms_code=terms_code,
        admitted_ranking_run=admitted_ranking_run,
        private_rate_receipts=private_rate_receipts,
    )


def _detail_impl(
    conn: sqlite3.Connection,
    rules: GameRules,
    prefs: Prefs,
    address: int,
    now: datetime | None = None,
    view: Mapping[str, Any] | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    admitted_ranking_run: int | None = None,
    private_rate_receipts: list[tuple[str, str | None, _Rate, _Rate | None]] | None = None,
) -> dict[str, Any] | None:
    """Describe current system facts, Powerplay tracking, factions, conflicts and BGS timing.

    A supplied dashboard contributes its other cards; the consulted Powerplay card uses current facts.
    If the dashboard is absent or has no `sections` key, no cards are added.
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    row = conn.execute(f"SELECT {SYSTEM_COLUMNS} FROM systems WHERE system_address = ?", (address,)).fetchone()
    if row is None:
        return None
    ctx = _observations(conn, rules, prefs, moment, address)
    system = ctx.systems.get(address)
    if system is None:  # hors du tableau de bord (ni tenu, ni en course pour ta puissance) : jugé de même
        system = _pp_system(row, rules.control)
        _settle_system(system, ctx.series.get(address, []), rules.control, ctx.cycle)
        ctx.systems[address] = system
    ctx.names.setdefault(address, system.name)
    cards = [
        dict(card)
        for section in (view or {}).get("sections", [])
        for card in section["cards"]
        if card["address"] == address
    ]
    if view is not None and "sections" in view:
        # A cached dashboard owns its other cards, but not this system's current Powerplay reading.
        cards = [card for card in cards if card["key"] not in (f"pp:{address}", f"acq:{address}")]
        current: Card | None = None
        if ctx.in_reach(system.position, address):
            if system.power == prefs.power and system.state in CONTROLLED_STATES:
                current = _defense_card(ctx, system, prefs.faction)
            elif system.power and system.state in CONTROLLED_STATES:
                in_range = system.position is not None and bool(ctx.support.near(system.position, prefs.power))
                current = _attack_card(ctx, system, prefs.faction, in_range)
            elif system.power is None:
                current = _acquisition_card(ctx, system, prefs.faction)
        if current is not None:
            current.target = target_kind(prefs, address)
            _add_effort_hours(
                conn,
                [current],
                rules,
                selection=market_selection.load(conn),
                admitted_ranking_run=admitted_ranking_run,
                private_rate_receipts=private_rate_receipts,
            )
            order = {key: rank for rank, (key, _title, _horizon) in enumerate(SECTIONS)}
            position = next(
                (
                    rank
                    for rank, card in enumerate(cards)
                    if order.get(card["section"], len(order)) > order[current.section]
                ),
                len(cards),
            )
            cards.insert(position, current.as_dict())
    since = moment - timedelta(days=rules.strategy.bgs.history_days)
    value = reading(ctx, system)
    track = system_track(ctx, system, value, since)
    # la courbe de position : les relevés des 14 jours tels que la piste les juge (décodés, recalculés au plus bas),
    # dernier état du système compris, comme l'encadré, la jauge et la projection (29/09/2026)
    pp_series = [
        {
            "at": point["at"],
            "progress": point["progress"],
            "status": point["status"],
            "state": point["state"],
            "power": point["power"],
            "reinforcement": point["reinforcement"],
            "undermining": point["counter"],
            "cycle": entry["cycle"],
        }
        for entry in track["cycles"]
        for point in entry["points"]
        if (_parse(point["at"]) or since) >= since
    ]
    windows: list[dict[str, Any]] = []
    for hours in rules.strategy.windows_hours:
        sub = replace(ctx, prefs=replace(prefs, window_hours=hours))
        reading_h = reading(sub, system)
        if reading_h is not None and reading_h.current:
            windows.append(
                {
                    "hours": hours,
                    "undermining": reading_h.window_undermining,
                    "reinforcement": reading_h.window_reinforcement,
                    "covered": reading_h.window_covered,
                    "estimated": reading_h.window_estimated,
                    "pace": reading_h.pace,
                    "projected": reading_h.projected if reading_h.can_compare else None,
                }
            )
    cycles = [
        {"cycle": cycle, "power": power, "reinforcement": r, "undermining": u, "erosion": e}
        for cycle, (power, r, u, e) in sorted(ctx.past.get(address, {}).items())
        if power or r or u or e  # un système inoccupé sans course n'a rien à montrer
    ]
    supporters = [
        {"address": a, "name": ctx.names.get(a, str(a)), "distance_ly": round(d, 1)}
        for a, d in ctx.support.supporters.get(address, [])
    ]
    dependents = [
        {"address": a, "name": ctx.names.get(a, str(a)), "distance_ly": round(d, 1)}
        for a, d in ctx.support.sole.get(address, [])
    ]
    faction_data = _faction_systems(
        conn,
        None,
        moment,
        rules.strategy.bgs.history_days,
        [address],
        tick_days=rules.strategy.bgs.tick_history_days,
    ).get(address)
    factions: list[dict[str, Any]] = []
    influence_series: dict[str, list[tuple[str, float]]] = {}
    tick = None
    conflicts: list[dict[str, Any]] = []
    if faction_data is not None:
        tick = tick_estimate(faction_data)
        conflicts = faction_data.conflicts
        for faction_row in sorted(faction_data.rows, key=lambda r: -(r.influence or 0.0)):
            runs = faction_data.runs.get(faction_row.faction, [])
            changes = influence_changes(runs)
            week = influence_at(runs, moment - timedelta(days=7)) if runs else None
            factions.append(
                {
                    "faction": faction_row.faction,
                    "allegiance": faction_row.allegiance,
                    "government": faction_row.government,
                    "influence": faction_row.influence,
                    "controlling": same_faction(faction_row.faction, faction_data.controller),
                    "followed": bool(prefs.faction) and same_faction(faction_row.faction, prefs.faction),
                    "state": faction_row.state,
                    "active": faction_row.active,
                    "pending": faction_row.pending,
                    "recovering": faction_row.recovering,
                    "delta_tick": (changes[-1][3] - changes[-1][2]) if changes else None,
                    "delta_week": (faction_row.influence - week)
                    if week is not None and faction_row.influence is not None
                    else None,
                }
            )
            points: list[tuple[str, float]] = []
            for run in runs:
                if run.influence is None:
                    continue
                points.append((iso_utc(run.first), run.influence))
                if run.last > run.first:
                    points.append((iso_utc(run.last), run.influence))
            if points:
                influence_series[faction_row.faction] = points
    data = {
        "address": address,
        "name": system.name,
        "power": system.power,
        "state": system.state,
        "progress": system.progress,
        "faction": system.faction,
        "government": system.government,
        "population": system.population,
        "distance_ly": ctx.distance(system.position),
        "observed_at": iso_utc(system.observed_at) if system.observed_at else None,
        "pp_source": system.pp_source,
        "reinforcement": system.reinforcement,
        "reading": value.as_dict() if value is not None else None,
        "band": rules.control.band(system.state),
        "cycle": {"cycle": ctx.cycle, "started_at": iso_utc(ctx.cycle_start), "tick_at": iso_utc(ctx.tick)},
        "windows": windows,
        "cycles": cycles,
        "pp_series": pp_series,
        "supporters": supporters,
        "dependents": dependents,
        "conflict_progress": system.conflict,
        "factions": factions,
        "influence_series": influence_series,
        "conflicts": conflicts,
        "tick": tick,
        "cards": cards,
        "pinned": address in prefs.target_systems,
        "target": target_kind(prefs, address),
        "track": track,
        "generated_at": iso_utc(moment),  # l'instant de la fiche : « tick dans … » de l'encadré
        "hq": bool(system.power and rules.hq_power(system.name) == system.power),
    }
    data["document"] = (
        detail_document(data, rules, moment)
        if lang is None
        else detail_document(data, rules, moment, lang=lang, terms_code=terms_code)
    )
    return data


def system_track(ctx: _Context, system: PPSystem, value: Reading | None, since: datetime) -> dict[str, Any]:
    """Le suivi Powerplay de la fiche (29 septembre 2026) : les cycles des 14 jours (renforcement, déstabilisation
    réelle et érosion du tick séparées, progression décodée), tes points cumulés depuis chaque tick, la course
    d'acquisition, ta part du cycle, la jauge et la projection au tick — tous les chiffres de `reading` et de
    `contribution`, rien recalculé à part. Voir docs/strategy.md, « Powerplay tracking of a system »."""
    rules, prefs = ctx.rules, ctx.prefs
    control = rules.control
    current = value is not None and value.current
    erosion = {ctx.cycle: value.erosion} if current and value is not None and value.erosion is not None else {}
    cycles = tracking.load_cycles(ctx.conn, rules, system.address, since, ctx.now, erosion=erosion)
    earned, actions = _timeline(ctx.conn, rules, prefs, system.address, since, ctx.now)
    merits = tracking.merits_from(earned, rules, cycles)
    mine = tracking.mine_series(cycles, merits)
    races = tracking.race_series(cycles)
    side = tracking.side(prefs.power, system.power, system.state, rules.hostile_states, _present(system))
    # la cible du jour, jour par jour : tes relevés, ce que les compteurs en disent, les jours proposés
    # (`emerit.focus`) ; là où tes mérites sapent, aujourd'hui est toujours listé (la case « ciblé aujourd'hui »)
    focus_days = focus.view(
        rules,
        prefs.power,
        cycles,
        merits,
        repo.system_focus_days(ctx.conn, system.address, rules=ctx.rules.focus),
        since=since,
        now=ctx.now,
        today_row=side == "undermining",
    )
    shares = _cycle_shares(ctx, cycles, merits, focus_days)
    band = control.band(system.state)
    gauge, projection = _gauge(ctx, system, value)
    return {
        "side": side,  # ce que tes mérites font ici : renfort, sape, acquisition
        "defender": system.power,
        "state": system.state,
        "upper_state": control.upper_state(system.state),
        "lower_state": control.lower_state(system.state),
        "band": band,
        "bands": dict(control.bands),  # la bande de chaque état : une période dans un autre état se lit dans la sienne
        "cycle": ctx.cycle,
        "cycle_start": iso_utc(ctx.cycle_start),
        "tick_at": iso_utc(ctx.tick),
        "cycles": [
            {**tracking.cycle_dict(cycle), "mine": mine.get(cycle.cycle, {}), "race": races.get(cycle.cycle, {})}
            for cycle in cycles
        ],
        "since": iso_utc(since),  # le début des 14 jours : la piste remonte au tick d'avant, les comptes non
        "unreadable": sum(cycle.count(PROGRESS_UNREADABLE, since) for cycle in cycles),
        "decoded": sum(cycle.count(PROGRESS_DECODED, since) for cycle in cycles),
        "recomputed": sum(cycle.count(PROGRESS_RECOMPUTED, since) for cycle in cycles),
        "clamped": sum(cycle.count(PROGRESS_CLAMPED, since) for cycle in cycles),
        "mine": shares.get(side or "") if side else None,
        "shares": shares,
        "gauge": gauge,
        "projection": projection,
        # les compteurs estimés en direct : le dernier relevé plus tes points d'après (un affichage, jamais un jugement)
        "live": _live(ctx, system, value, shares),
        "race_now": _race_now(control, system),
        "thresholds": {"conflict": control.conflict_threshold, "acquisition": control.acquisition_threshold},
        "rates": {kind: rules.merits_per_cp(kind) for kind in tracking.KINDS},
        # les mérites par point appliqués à tes gains des 14 jours, sorte par sorte (avant et après ton entrée dans
        # l'escadron, cible du jour relevée) : la légende de ta courbe dit ceux-là
        "applied_rates": {kind: tracking.applied_rates(merits, kind) for kind in tracking.KINDS},
        "sample_gap_minutes": control.sample_gap_minutes,  # le chemin du tick au premier relevé se dit estimé au-delà
        # tes actions pour la faction suivie dans ce système, datées (repères BGS), et leur somme depuis le tick
        "faction": prefs.faction,
        "faction_actions": actions,
        "faction_work": tracking.faction_work(actions, ctx.cycle_start),
        "focus_days": focus_days,
    }


def _cycle_shares(
    ctx: _Context,
    cycles: Sequence[tracking.Cycle],
    merits: Sequence[tracking.Merit],
    focus_days: Mapping[str, Any] | None = None,
    address: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Tes parts du cycle en cours dans un système, sorte par sorte (`tracking.system_share`, du tick à maintenant) :
    celles de la fiche, et celles dont part l'estimation en direct de l'écran Ici (`_live`). `focus_days` : la cible
    Powerplay de ta puissance, jour par jour (`focus.view`), pour nommer les jours que les compteurs proposent
    ciblés ; sans elle (l'écran Ici, qui ne charge que le cycle), `address` : les jours proposés se lisent sur les
    relevés du cycle (`focus.pending`)."""
    rules = ctx.rules
    shares = {}
    for kind in tracking.KINDS:
        if not any(merit.kind == kind and merit.at >= ctx.cycle_start for merit in merits):
            continue
        share = tracking.system_share(rules, cycles, merits, kind, ctx.cycle_start, ctx.now, power=ctx.prefs.power)
        if kind == "undermining" and (focus_days is not None or address is not None):
            # les jours du cycle que les compteurs proposent ciblés : ta part les nomme, comme dans le Bilan
            if focus_days is not None:
                entries = focus_days["days"]
            else:
                noted = repo.system_focus_days(ctx.conn, int(address or 0), rules=rules.focus)
                entries = focus.days(rules, ctx.prefs.power, cycles, merits, noted, since=ctx.cycle_start, now=ctx.now)
            focus.attach_proposals(share, entries, rules, merits, ctx.cycle_start, ctx.now)
        shares[kind] = share.as_dict()
    return shares


def _live(
    ctx: _Context, system: PPSystem, value: Reading | None, shares: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    """Les compteurs du système estimés en direct (30 septembre 2026, `tracking.live_estimate`) : ceux du dernier
    relevé du cycle (la déstabilisation réelle et la marge de la lecture, le renforcement du système, les points de ta
    puissance dans une course d'acquisition) plus tes points qu'il ne compte pas encore (gagnés depuis, ou juste avant
    lui et pas encore inscrits par le jeu) ; sans relevé du cycle, tes points depuis le tick. None quand le relevé
    compte tous tes points. Avec l'âge du dernier relevé (`age_hours`), la position qu'il porte (`reading_progress`), si
    elle est un majorant (`bound`), le retard du compteur (`lag_minutes`, `ControlRules.counter_lag_minutes`) et l'âge
    de ton dernier gain (`gain_age_minutes`) : un relevé frais ne montre tes points qu'une fois ce retard passé. En
    déstabilisation, `focus_proposed` : les jours du cycle où les compteurs proposent la cible Powerplay de ta puissance
    que tu n'as pas relevée (tes points de ces jours sont alors estimés trop haut). Un affichage : `reading`, les
    cartes, les alertes et la projection au tick n'en lisent rien."""
    control = ctx.rules.control
    current = system.observed_at is not None and system.cycle == ctx.cycle
    readings: dict[str, float | None] = {}
    margin = band = None
    if current:
        if value is not None and value.current:
            readings = {"undermining": value.undermining, "reinforcement": system.reinforcement}
            margin, band = value.margin, value.band
        elif system.state == "Unoccupied":
            mine = canonical_power(ctx.prefs.power) or ctx.prefs.power
            progress = system.conflict.get(mine or "")
            readings = {"acquisition": progress * control.acquisition_threshold if progress is not None else None}
    current_power = canonical_power(ctx.prefs.power)
    if "acquisition" in shares and (
        not current_power or shares["acquisition"].get("power", current_power) != current_power
    ):
        shares = {kind: share for kind, share in shares.items() if kind != "acquisition"}
    live = tracking.live_estimate(
        shares, observed_at=system.observed_at if current else None, readings=readings, margin=margin, band=band
    )
    if live is None:
        return None
    observed = system.observed_at
    live["age_hours"] = max(0.0, (ctx.now - observed).total_seconds() / 3600.0) if observed is not None else None
    live["bound"] = bool(value is not None and value.bound)
    live["reading_progress"] = system.progress if margin is not None else None
    live["lag_minutes"] = control.counter_lag_minutes
    gained = _parse(live.get("last_gain_at"))
    live["gain_age_minutes"] = max(0.0, (ctx.now - gained).total_seconds() / 60.0) if gained is not None else None
    sapped = shares.get("undermining") or {}
    estimated = "undermining" in live["counters"]
    live["focus_proposed"] = list(sapped.get("focus_proposed") or []) if estimated else []
    live["focus_probable"] = list(sapped.get("focus_probable") or []) if estimated else []
    live["focus_powers"] = dict(sapped.get("focus_powers") or {}) if estimated else {}
    live["focus_power"] = sapped.get("power", current_power)
    return live


def _timeline(
    conn: sqlite3.Connection, rules: GameRules, prefs: Prefs, address: int, since: datetime, now: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(tes gains datés, tes actions pour la faction suivie depuis `since`) dans un système, lus cycle par cycle sur les
    bornes du Bilan (« depuis le tick », « cycle précédent ») : les doublons du jeu s'écartent d'après le relevé
    `Powerplay` d'avant la période, et une autre borne en écarterait d'autres ; la fiche dit ainsi les mêmes mérites que
    le Bilan."""
    earned: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    for number in range(cycle_id(since), cycle_id(now) + 1):
        done = contribution.timeline(
            conn,
            rules,
            power=prefs.power,
            faction=prefs.faction,
            address=address,
            start=cycle_start(number),
            end=min(now, cycle_start(number + 1)),
        )
        earned.extend(done["merits"])
        actions.extend(entry for entry in done["faction"] if (_parse(entry["at"]) or since) >= since)
    return earned, actions


def focus_days(
    conn: sqlite3.Connection, rules: GameRules, prefs: Prefs, address: int, now: datetime | None = None
) -> dict[str, Any] | None:
    """La cible du jour d'un seul système pour l'écran Ici (29 septembre 2026) : les jours de déstabilisation des 14
    derniers jours, tes relevés, ce que les compteurs en disent et les jours proposés (`focus.view`), comme la fiche ;
    None hors de la table des systèmes."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    row = conn.execute(
        "SELECT name, controlling_power, powerplay_state, powers, conflict_progress FROM systems"
        " WHERE system_address = ?",
        (int(address),),
    ).fetchone()
    if row is None:
        return None
    since = moment - timedelta(days=rules.strategy.bgs.history_days)
    cycles = tracking.load_cycles(conn, rules, int(address), since, moment)
    earned, _actions = _timeline(conn, rules, prefs, int(address), since, moment)
    merits = tracking.merits_from(earned, rules, cycles)
    noted = repo.system_focus_days(conn, int(address), rules=rules.focus)
    # là où tes mérites sapent, aujourd'hui est toujours listé : sa case est « ciblé aujourd'hui »
    side = tracking.side(
        prefs.power,
        row["controlling_power"],
        row["powerplay_state"],
        rules.hostile_states,
        stored_powers(row["powers"], row["conflict_progress"]),
    )
    data = focus.view(
        rules, prefs.power, cycles, merits, noted, since=since, now=moment, today_row=side == "undermining"
    )
    return {**data, "address": int(address), "name": str(row["name"] or address)}


def _gauge(
    ctx: _Context, system: PPSystem, value: Reading | None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(jauge, projection) d'un système, en fractions de sa bande : la jauge du jeu (départ du cycle avant l'érosion du
    tick, érosion, déstabilisation réelle, renforcement, position, position au tick, plus bas que le jeu écrive) et la
    projection au tick, la marge et le rythme de la lecture (`reading`) divisés par la bande, jamais recalculés ; (None,
    None) sans relevé du cycle. La même pour la fiche et l'écran Ici (`system_gauge`). `bound` : la position est un
    majorant (écrite au plus bas, sans relevé du cycle pour la recalculer)."""
    control = ctx.rules.control
    band = control.band(system.state)
    if value is None or not value.current or not band or system.progress is None or not value.can_compare:
        return None, None
    start = system.progress + (system.undermining - system.reinforcement) / band
    gauge = {
        "start": start,
        "after_erosion": start - value.erosion / band,
        "erosion": value.erosion / band,
        "undermining": value.undermining / band,
        "reinforcement": system.reinforcement / band,
        "current": system.progress,
        "projected": value.projected / band if value.pace is not None else None,
        "lowest_written": control.lowest_progress(system.state),
        "bound": value.bound,
    }
    projection = None
    if value.pace is not None and system.observed_at is not None:
        projection = {
            "from_at": iso_utc(system.observed_at),
            "from_progress": system.progress,
            "tick_at": iso_utc(ctx.tick),
            "progress": value.projected / band,
            "margin": value.projected,
            "pace": value.pace,
            "pace_source": value.pace_source,
        }
    return gauge, projection


def _race_now(control: ControlRules, system: PPSystem) -> list[dict[str, Any]]:
    """La course d'acquisition du dernier relevé, puissance par puissance, la plus haute d'abord (points : la
    progression de conflit × le seuil d'acquisition)."""
    return sorted(
        (
            {"power": name, "progress": progress, "points": progress * control.acquisition_threshold}
            for name, progress in system.conflict.items()
        ),
        key=lambda entry: -entry["points"],
    )


def system_gauge(
    conn: sqlite3.Connection, rules: GameRules, prefs: Prefs, address: int, now: datetime | None = None
) -> dict[str, Any] | None:
    """Où en est un seul système, pour l'écran Ici (29 septembre 2026) : la lecture de l'écran Stratégie (`reading`,
    sur les seuls relevés du cycle de ce système, sans charger le tableau de bord), la jauge et la projection de la
    fiche (`_gauge`), la course d'acquisition, et les compteurs estimés en direct (`_live`, d'après tes parts du
    cycle, lues comme la fiche) ; les mêmes clés que la fiche (`detail`), `track` réduite à ce que la jauge dit. None
    hors de la table des systèmes."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    row = conn.execute(f"SELECT {SYSTEM_COLUMNS} FROM systems WHERE system_address = ?", (int(address),)).fetchone()
    if row is None:
        return None
    control = rules.control
    system = _pp_system(row, control)
    cycle = cycle_id(moment)
    ctx = _Context(
        conn=conn,
        rules=rules,
        prefs=prefs,
        now=moment,
        cycle=cycle,
        cycle_start=cycle_start(cycle),
        tick=cycle_start(cycle + 1),
        systems={system.address: system},
        series=_load_series(conn, cycle, control, address=system.address),
        past={},
        support=Support({}, rules.mining_rules.acquisition_range_ly),
        carriers=set(),
        names={system.address: system.name},
    )
    _settle_system(system, ctx.series.get(system.address, []), control, cycle)
    value = reading(ctx, system)
    gauge, projection = _gauge(ctx, system, value)
    # tes parts du cycle, comme la fiche (mêmes relevés, même érosion, mêmes gains) : l'estimation en direct en part
    erosion = {cycle: value.erosion} if value is not None and value.current and value.erosion is not None else {}
    cycles = tracking.load_cycles(conn, rules, system.address, ctx.cycle_start, moment, erosion=erosion)
    earned, _actions = _timeline(conn, rules, prefs, system.address, ctx.cycle_start, moment)
    shares = _cycle_shares(ctx, cycles, tracking.merits_from(earned, rules, cycles), address=system.address)
    return {
        "address": system.address,
        "name": system.name,
        "power": system.power,
        "state": system.state,
        "progress": system.progress,
        "reinforcement": system.reinforcement,
        "observed_at": iso_utc(system.observed_at) if system.observed_at else None,
        "pp_source": system.pp_source,
        "reading": value.as_dict() if value is not None else None,
        "cycle": {"cycle": cycle, "started_at": iso_utc(ctx.cycle_start), "tick_at": iso_utc(ctx.tick)},
        "generated_at": iso_utc(moment),
        "hq": rules.hq_power(system.name) == system.power,
        "track": {
            "side": tracking.side(prefs.power, system.power, system.state, rules.hostile_states, _present(system)),
            "defender": system.power,
            "state": system.state,
            "upper_state": control.upper_state(system.state),
            "lower_state": control.lower_state(system.state),
            "band": control.band(system.state),
            "gauge": gauge,
            "projection": projection,
            "live": _live(ctx, system, value, shares),
            "race_now": _race_now(control, system),
            "thresholds": {"conflict": control.conflict_threshold, "acquisition": control.acquisition_threshold},
            "rates": {kind: rules.merits_per_cp(kind) for kind in tracking.KINDS},  # l'infobulle les dit
        },
    }


def _cycles_ago(data: Mapping[str, Any], *, lang: Lang | None = None, code: str | None = None) -> str:
    """« cycle précédent », « il y a 5 cycles » : l'âge en cycles du dernier relevé du système, comme l'encadré."""
    observed = _parse(data.get("observed_at"))
    current = (data.get("cycle") or {}).get("cycle")
    gap = int(current) - cycle_id(observed) if observed is not None and current is not None else 1
    if lang is not None:
        return (
            say(Msg(N_("cycle précédent")), lang, code)
            if gap <= 1
            else say(Plural(*Nn_("il y a {0} cycle", "il y a {0} cycles"), gap, gap), lang, code)
        )
    return "cycle précédent" if gap <= 1 else f"il y a {gap} cycles"


def detail_document(
    data: Mapping[str, Any],
    rules: GameRules,
    now: datetime,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Document:
    """La fiche d'un système en document (HTML de la fenêtre, texte du terminal)."""

    def label(message: str) -> str:
        return message if lang is None else lang.tr(message)

    code = TERMS if lang is None else terms_code or lang.code

    def effect(key: str, *, mark: bool = False) -> str:
        return marked_term("effect", key, code, inline=True) if mark else terms.term("effect", key, code)

    facts: list[Fact] = []
    if data.get("power"):
        facts.append(
            Fact(
                "powerplay",
                "Powerplay",
                f"{marked_term('pp_state', data.get('state'), code)} "
                + (of_name(data["power"]) if lang is None else say(Of(data["power"]), lang, code)),
            )
        )
    elif data.get("state"):
        facts.append(Fact("powerplay", "Powerplay", marked_term("pp_state", data.get("state"), code)))
    value = data.get("reading")
    if value:
        # écrite au plus bas que le jeu écrive, sans relevé du cycle pour la recalculer : un majorant
        most = "au plus " if value.get("bound") else ""
        margin = (
            f"{most}{_signed(value['margin'])}"
            if lang is None
            else say(_most(value, Signed(value["margin"])), lang, code)
        )
        progress = (
            f"{most}{_pct(data.get('progress'))}"
            if lang is None
            else say(_most(value, Pct(data.get("progress"))), lang, code)
        )
        facts.append(
            Fact(
                "margin",
                label(N_("Marge")),
                label(
                    N_("{0} pts ({1} de la bande de {2})") if lang is None else N_("{0} PC ({1} de la bande de {2})")
                ).format(
                    margin,
                    progress,
                    _num(value["band"]) if lang is None else say(Num(value["band"]), lang, code),
                ),
            )
        )
        if value.get("current") and value.get("pace") is not None:
            projected = (
                f"{most}{_signed(value['projected'])}"
                if lang is None
                else say(_most(value, Signed(value["projected"])), lang, code)
            )
            facts.append(
                Fact(
                    "at_tick",
                    label(N_("Au tick")),
                    label(N_("{0} pts si le rythme tient") if lang is None else N_("{0} PC si le rythme tient")).format(
                        projected
                    ),
                )
            )
        if value.get("current"):
            # « Compteurs du cycle » : « Cycle » est le mot de tes mérites du cycle (synthèse d'Ici), une autre chose
            facts.append(
                Fact(
                    "counters",
                    label(N_("Compteurs du cycle")),
                    (
                        f"renforcement {_num(data.get('reinforcement'))}, déstabilisation réelle"
                        f" {_num(value.get('undermining'))}, érosion du tick {_num(value.get('erosion'))}"
                        if lang is None
                        else label(N_("{0} {1}, {2} réelle {3}, érosion du tick {4}")).format(
                            effect("reinforcement", mark=True),
                            say(Num(data.get("reinforcement")), lang, code),
                            effect("undermining", mark=True),
                            say(Num(value.get("undermining")), lang, code),
                            say(Num(value.get("erosion")), lang, code),
                        )
                    ),
                )
            )
            if value.get("counter") is not None and value.get("undermining") is None:
                raw = Num(value["counter"])
                facts.append(
                    Fact(
                        "raw_undermining",
                        label(N_("Compteur brut de déstabilisation")),
                        str(raw) if lang is None else say(raw, lang, code),
                    )
                )
        # l'âge du relevé du cycle, à la minute comme dans l'encadré (« il y a 1 h 43 », jamais « il y a 2 h » à côté)
        when = (
            (_age_fine(value.get("age_hours")) if value.get("current") else _age(value.get("age_hours")))
            if lang is None
            else say(Ago(value.get("age_hours"), fine=bool(value.get("current"))), lang, code)
        )
        cycles_ago = _cycles_ago(data) if lang is None else _cycles_ago(data, lang=lang, code=code)
        facts.append(Fact("reading", label(N_("Relevé")), when if value.get("current") else f"{when} ({cycles_ago})"))
    track = data.get("track") or {}
    if (
        any(track.get(key) for key in ("decoded", "recomputed", "clamped", "unreadable"))
        if lang is None
        else any(
            type(track.get(key)) is int and track[key] > 0 for key in ("decoded", "recomputed", "clamped", "unreadable")
        )
    ):
        # sous le plancher, le jeu écrit parfois la progression enroulée, et jamais plus bas qu'une borne sous
        # laquelle elle continue : décodée ou recalculée depuis les compteurs, elle compte (29 septembre 2026)
        parts = []
        if track.get("decoded"):
            parts.append(
                f"{track['decoded']} relevé(s) sous le plancher écrit(s) « enroulé(s) » par le jeu,"
                " décodé(s) et jugé(s)"
            )
        if track.get("recomputed"):
            # la borne est celle de l'état du relevé, qui a pu changer depuis : elle n'est pas répétée ici
            parts.append(
                f"{track['recomputed']} relevé(s) écrit(s) au plus bas que le jeu écrive, recalculé(s) depuis les"
                " compteurs"
            )
        if track.get("clamped"):
            parts.append(f"{track['clamped']} relevé(s) au plus bas sans relevé pour le recalculer : un majorant")
        if track.get("unreadable"):
            parts.append(f"{track['unreadable']} relevé(s) illisible(s) écarté(s)")
        if lang is not None:
            parts = []
            for key, words in (
                (
                    "decoded",
                    Nn_(
                        "{0} relevé sous le plancher écrit « enroulé » par le jeu, décodé et jugé",
                        "{0} relevés sous le plancher écrits « enroulés » par le jeu, décodés et jugés",
                    ),
                ),
                (
                    "recomputed",
                    Nn_(
                        "{0} relevé écrit au plus bas que le jeu écrive, recalculé depuis les compteurs",
                        "{0} relevés écrits au plus bas que le jeu écrive, recalculés depuis les compteurs",
                    ),
                ),
                (
                    "clamped",
                    Nn_(
                        "{0} relevé au plus bas sans relevé pour le recalculer : un majorant",
                        "{0} relevés au plus bas sans relevé pour les recalculer : des majorants",
                    ),
                ),
                ("unreadable", Nn_("{0} relevé illisible écarté", "{0} relevés illisibles écartés")),
            ):
                count = track.get(key)
                if type(count) is int and count > 0:
                    parts.append(say(Plural(*words, count, Num(count)), lang, code))
        facts.append(
            Fact(
                "decoding",
                label(N_("Décodage")),
                label(SEMICOLON).join(parts)
                + (
                    f" (sur {rules.strategy.bgs.history_days} jours)"
                    if lang is None
                    else say(
                        Plural(
                            *Nn_(" (sur {0} jour)", " (sur {0} jours)"),
                            rules.strategy.bgs.history_days,
                            rules.strategy.bgs.history_days,
                        ),
                        lang,
                        code,
                    )
                ),
            )
        )
    if data.get("faction"):
        owner = next((f for f in data.get("factions") or [] if same_faction(f["faction"], data["faction"])), None)
        allegiance = marked_term("allegiance", owner["allegiance"], code) if owner and owner.get("allegiance") else None
        government = marked_term("government", (owner or {}).get("government") or data.get("government"), code)
        facts.append(
            Fact(
                "faction",
                label(N_("Faction")),
                f"{data['faction']} ({', '.join(x for x in (allegiance, government) if x)})",
            )
        )
    if data.get("population") is not None:
        facts.append(
            Fact(
                "population",
                label(N_("Population")),
                _num(data["population"]) if lang is None else say(Num(data["population"]), lang, code),
            )
        )
    if data.get("distance_ly") is not None:
        facts.append(Fact("distance", label(N_("Distance")), label(N_("{0:.0f} al")).format(data["distance_ly"])))
    if data.get("tick"):
        start, end = tick_bounds(data["tick"])
        facts.append(
            Fact(
                "bgs_tick",
                label(N_("Tick BGS")),
                label(N_("entre {0} et {1} UTC (estimé d'après les relevés EDDN)")).format(start, end),
            )
        )
    # les cartes du système, en français comme le reste de la fiche (`str()` d'un message), puis leurs chiffres
    cards = data.get("cards") or []
    sections: list[Section] = card_sections(cards) if lang is None else card_sections(cards, lang, code)
    sections.extend(metrics_sections(cards) if lang is None else metrics_sections(cards, lang=lang, code=code))
    if data.get("windows"):
        unknown_pace = "?"
        if value and value.get("incomplete"):
            unknown_pace = label(INCOMPLETE_WORDS)
        elif value and value.get("erosion") is None and value.get("projected") is None:
            unknown_pace = label(NO_BASIS_WORDS)
        section = Section(
            "Déstabilisation et renforcement récents"
            if lang is None
            else label(N_("{0} et {1} récents")).format(effect("undermining"), effect("reinforcement")),
            key="recent",
        )
        rows = [
            [
                f"{w['hours']} h" + (" *" if w["estimated"] else ""),
                _num(w["undermining"]) if lang is None else say(Num(w["undermining"]), lang, code),
                _num(w["reinforcement"]) if lang is None else say(Num(w["reinforcement"]), lang, code),
                (
                    f"{_num(abs(w['pace']))} pts/h {'de déstabilisation' if w['pace'] > 0 else 'de renforcement'}"
                    if lang is None
                    else label(N_("{0} PC/h de {1}")).format(
                        say(Num(abs(w["pace"])), lang, code),
                        effect("undermining" if w["pace"] > 0 else "reinforcement", mark=True),
                    )
                )
                if w["pace"] is not None
                else unknown_pace,
                # la projection d'un majorant en est un aussi
                "?"
                if w["projected"] is None
                else (
                    say(_most(value, Signed(w["projected"])))
                    if lang is None
                    else say(_most(value, Signed(w["projected"])), lang, code)
                )
                if value
                else (_signed(w["projected"]) if lang is None else say(Signed(w["projected"]), lang, code)),
            ]
            for w in data["windows"]
        ]
        section.table(
            Table(
                ("Fenêtre", "Déstabilisation réelle", "Renforcement", "Rythme net", "Au tick")
                if lang is None
                else (
                    label(N_("Fenêtre")),
                    label(N_("{0} réelle")).format(effect("undermining")),
                    effect("reinforcement"),
                    label(N_("Rythme net")),
                    label(N_("Au tick")),
                ),
                rows,
                numeric=frozenset({1, 2, 4}),
            )
        )
        if any(w["estimated"] for w in data["windows"]):
            section.note(
                label(
                    N_(
                        "* début de fenêtre estimé : interpolé entre les deux relevés qui l'encadrent, ou entre le tick"
                        " et le premier relevé du cycle."
                    )
                )
            )
        if value and value.get("erosion"):
            section.note(
                f"Érosion du tick : {_num(value['erosion'])} pts inscrits d'un bloc au compteur de déstabilisation"
                " au tick, retirés de la déstabilisation et de tout rythme : ce n'est pas une déstabilisation ennemie."
                if lang is None
                else label(
                    N_(
                        "Érosion du tick : {0} PC inscrits d'un bloc au compteur de {1} au tick, retirés de {1} et de"
                        " tout rythme : ce n'est pas une action ennemie."
                    )
                ).format(say(Num(value["erosion"]), lang, code), effect("undermining", mark=True))
            )
        sections.append(section)
    if data.get("cycles"):
        section = Section(label(N_("Cycles précédents (dernier relevé de chacun)")), key="past_cycles")
        section.table(
            Table(
                ("Cycle", "Puissance", "Déstabilisation réelle", "Érosion du tick", "Renforcement")
                if lang is None
                else (
                    label(N_("Cycle")),
                    label(N_("Puissance")),
                    label(N_("{0} réelle")).format(effect("undermining")),
                    label(N_("Érosion du tick")),
                    effect("reinforcement"),
                ),
                [
                    [
                        str(c["cycle"]),
                        c["power"] or "?",
                        _num(c["undermining"]) if lang is None else say(Num(c["undermining"]), lang, code),
                        "?"
                        if c["undermining"] is None
                        else (
                            _num(c.get("erosion") or 0) if lang is None else say(Num(c.get("erosion") or 0), lang, code)
                        ),
                        _num(c["reinforcement"]) if lang is None else say(Num(c["reinforcement"]), lang, code),
                    ]
                    for c in data["cycles"]
                ],
                numeric=frozenset({2, 3, 4}),
            )
        )
        sections.append(section)
    if data.get("supporters") or data.get("dependents"):
        section = Section(label(N_("Soutiens")), key="supports")
        if data.get("supporters"):
            section.p(
                label(N_("Soutenu par : {0}")).format(
                    ", ".join(
                        label(N_("{0} ({1:.0f} al)")).format(s["name"], s["distance_ly"]) for s in data["supporters"]
                    )
                )
            )
        if data.get("dependents"):
            section.p(
                label(N_("Seul soutien de : {0}")).format(
                    ", ".join(
                        label(N_("{0} ({1:.0f} al)")).format(s["name"], s["distance_ly"]) for s in data["dependents"]
                    )
                )
            )
        sections.append(section)
    racing = sorted(
        ((power, progress) for power, progress in (data.get("conflict_progress") or {}).items() if progress > 0),
        key=lambda item: -item[1],
    )
    if racing:
        section = Section(
            "Course d'acquisition" if lang is None else label(N_("Course : {0}")).format(effect("acquisition")),
            key="race",
        )
        threshold = rules.control.acquisition_threshold
        section.table(
            Table(
                tuple(label(message) for message in (N_("Puissance"), N_("Progression"), N_("Points")))
                if lang is None
                else (label(N_("Puissance")), label(N_("Progression")), label(N_("PC"))),
                [
                    [
                        power,
                        _pct(progress, 0) if lang is None else say(Pct(progress, 0), lang, code),
                        _num(progress * threshold) if lang is None else say(Num(progress * threshold), lang, code),
                    ]
                    for power, progress in racing
                ],
                numeric=frozenset({1, 2}),
            )
        )
        section.note(
            f"Conflit à {_num(rules.control.conflict_threshold)} pts, acquisition à {_num(threshold)} pts :"
            " au jeudi, le plus haut score au-delà du seuil l'emporte."
            if lang is None
            else label(
                N_("Conflit à {0} PC, {1} à {2} PC : au jeudi, le plus haut score au-delà du seuil l'emporte.")
            ).format(
                say(Num(rules.control.conflict_threshold), lang, code),
                effect("acquisition", mark=True),
                say(Num(threshold), lang, code),
            )
        )
        sections.append(section)
    if data.get("factions"):
        section = Section(label(N_("Factions")), key="factions")
        section.table(
            Table(
                (
                    label(N_("Faction")),
                    label(N_("Allégeance")),
                    label(N_("Gouvernement")),
                    label(N_("Influence")),
                    label(N_("Dernier tick")),
                    label(N_("7 jours")),
                    label(N_("États")),
                    label(N_("En attente")),
                ),
                [
                    [
                        f["faction"] + (label(N_(" (contrôle)")) if f["controlling"] else ""),
                        marked_term("allegiance", f["allegiance"], code),
                        marked_term("government", f["government"], code),
                        _pct(f["influence"]) if lang is None else say(Pct(f["influence"]), lang, code),
                        (_points(f["delta_tick"]) if lang is None else say(Pts(f["delta_tick"]), lang, code))
                        if f["delta_tick"] is not None
                        else "-",
                        (_points(f["delta_week"]) if lang is None else say(Pts(f["delta_week"]), lang, code))
                        if f["delta_week"] is not None
                        else "-",
                        marked_states(f["active"], code)
                        if lang is None
                        else marked_states(f["active"], code, ui_lang=lang),
                        (
                            marked_states(f["pending"], code)
                            if lang is None
                            else marked_states(f["pending"], code, ui_lang=lang)
                        )
                        if f["pending"]
                        else "-",
                    ]
                    for f in data["factions"]
                ],
                numeric=frozenset({3, 4, 5}),
                highlight=frozenset(i for i, f in enumerate(data["factions"]) if f["followed"]),
            )
        )
        sections.append(section)
    if data.get("conflicts"):
        section = Section(label(N_("Conflits")), key="conflicts")
        section.table(
            Table(
                tuple(
                    label(message)
                    for message in (N_("Type"), N_("Statut"), N_("Camp 1"), N_("Jours"), N_("Camp 2"), N_("Enjeux"))
                ),
                [
                    [
                        marked_term("war_type", c.get("war_type"), code),
                        say(_conflict_status(True), lang, code)
                        if c.get("status") == "active"
                        else label(N_("en attente") if c.get("status") == "pending" else N_("terminé")),
                        str(c["faction1"]),
                        f"{ours if (ours := conflict_days(c.get('won_days1'))) is not None else '?'}"
                        f"–{theirs if (theirs := conflict_days(c.get('won_days2'))) is not None else '?'}",
                        str(c["faction2"]),
                        " / ".join(str(s) for s in (c.get("stake1"), c.get("stake2")) if s) or "-",
                    ]
                    for c in data["conflicts"]
                ],
            )
        )
        sections.append(section)
    status = data["cards"][0]["severity"] if data.get("cards") else ""
    return Document(name=str(data["name"]), status=status, facts=facts, sections=sections, kind="strategy")


def card_sections(cards: Sequence[Mapping[str, Any]], lang: Lang = FRENCH, code: str | None = None) -> list[Section]:
    """Les consignes des cartes d'un système, une section par carte, dans une langue (`lang`, le français de la fiche
    par défaut ; `code`, le client des termes) : son constat et sa gravité en titre, ses avertissements en entier (la
    juridiction, puis les raisons qui avertissent : relevé ancien, porte-vaisseaux de forteresse, activités écartées
    ici, comme sur la carte de la fenêtre), l'aide de juridiction, ses autres raisons, « Que faire ». La fiche Stratégie
    et la facette « Quoi faire » de la fiche unique les montrent."""
    sections: list[Section] = []
    for card in cards:
        headline = say(card["headline"], lang, code)
        key = str(card.get("severity") or "")
        # la gravité en minuscules, comme la fiche l'a toujours écrite (« — critique ») ; son mot dans la langue
        severity = say(Msg(SEVERITY_LABELS[key]), lang, code).lower() if key in SEVERITY_LABELS else key
        section = Section(f"{headline[:1].upper()}{headline[1:]} — {severity}", key=f"card:{card['key']}")
        warned, others = split_reasons(card)
        for warning in card_warnings(card, lang, code):
            section.strong(warning)
        for reason in warned:
            section.strong(f"{WARNING_SIGN} {say(reason.text, lang, code)}")
        if card.get("jurisdiction_help"):
            section.note(say(card["jurisdiction_help"], lang, code))
        section.bullets([say(reason.text, lang, code) for reason in others])
        actions = local_actions(card)
        if actions:
            section.strong(say(Msg(WHAT_TO_DO), lang, code))
            section.bullets([say(action, lang, code) for action in actions])
        sections.append(section)
    return sections


def metrics_sections(
    cards: Sequence[Mapping[str, Any]],
    *,
    lang: Lang | None = None,
    code: str | None = None,
) -> list[Section]:
    """« Chiffres » de chaque carte (ses `Metric` : marge, déstabilisation récente, cycle, au tick, effort…), une table
    par carte, en français comme la fiche : la facette « Powerplay et BGS » et `emerit strategy show` les montrent (lot
    B, tranche 4 ; l'écran Stratégie en montrait quatre sur la carte, jamais dans une fiche)."""
    sections: list[Section] = []
    for card in cards:
        rows = [
            [say(label), say(value)] if lang is None else [say(label, lang, code), say(value, lang, code)]
            for _key, label, value in card.get("metrics") or []
        ]
        if not rows:
            continue
        headline = say(card["headline"]) if lang is None else say(card["headline"], lang, code)
        title = f"Chiffres : {headline}" if lang is None else lang.tr(N_("Chiffres : {0}")).format(headline)
        section = Section(title, key=f"metrics:{card['key']}")
        section.table(
            Table(("Chiffre", "Valeur") if lang is None else (lang.tr(N_("Chiffre")), lang.tr(N_("Valeur"))), rows)
        )
        sections.append(section)
    return sections


# --- texte pour le terminal -----------------------------------------------------------------------------------------


def _reason_text(reason: Any) -> Any:
    """Le texte d'une raison (`Reason`) ; une raison d'avant les sortes est son texte."""
    return reason.text if isinstance(reason, Reason) else reason


def text_report(view: Mapping[str, Any], *, limit: int | None = None) -> str:
    """Le tableau de bord en texte : synthèses, puis chaque section et ses cartes."""
    lines: list[str] = []
    cycle = view["cycle"]
    lines.append(
        f"Stratégie — {view['power']}"
        + (f" et {view['faction']}" if view.get("faction") else "")
        + f" ; tick Powerplay dans {_hours(cycle['hours_to_tick'])} (cycle {cycle['cycle']})"
    )
    summary = view["power_summary"]
    lines.append(
        f"  {systems_text(summary['systems'], summary['by_state'], FRENCH, TERMS)} ; relevés ce cycle"
        f" {summary['observed']}, dont"
        f" {summary['recent']} depuis 24 h ; angles morts {summary['blind']}"
        + (f" (dont {summary['unreadable']} illisible(s))" if summary.get("unreadable") else "")
        + (f" ; jugés sur une progression décodée ou recalculée {summary['decoded']}" if summary.get("decoded") else "")
    )
    lines.append(
        f"  {DEFEND_WORDS.format(summary['defend'])} · {VERIFY_WORDS.format(summary['verify'])} ;"
        f" {undermined_text(summary, view.get('window_hours'))} ; prêts à monter {summary['rising']}"
    )
    lines.append(f"  {power_wide_text(summary)} ; cycle : {totals_text(summary)}")
    faction = view.get("faction_summary")
    if faction:
        lines.append(
            f"  {faction['faction']} : présente dans {faction['present']} systèmes,"
            f" en contrôle {faction['controlled']} ;"
            f" conflits {faction['conflicts']} en cours"
            f" ({faction['days_won'] if faction['days_won'] is not None else '?'}"
            f"–{faction['days_lost'] if faction['days_lost'] is not None else '?'} jours),"
            f" {faction['pending_conflicts']} en attente ; historique {faction['history_days']} j"
        )
    for section in view["sections"]:
        cards = section["cards"]
        shown = cards if limit is None else cards[:limit]
        lines.append("")
        lines.append(f"{section['title']} ({section['horizon']}) : {len(cards)}")
        for card in shown:
            where = f" · {card['distance_ly']:.0f} al" if card.get("distance_ly") is not None else ""
            pin = target_mark(card.get("target")) if card.get("pinned") else ""
            badges = ", ".join(say(badge) for badge in card["badges"])
            lines.append(f"  [{card['severity']}] {pin}{card['name']} — {say(card['headline'])} ({badges}{where})")
            for warning in card_warnings(card):
                lines.append(f"      {warning}")
            for metric in card["metrics"]:
                lines.append(f"      {say(metric.label)} : {say(metric.value)}")
            for reason in card["reasons"][:3]:
                lines.append(f"      · {say(_reason_text(reason))}")
        if limit is not None and len(cards) > limit:
            lines.append(f"  … {len(cards) - limit} autre(s)")
    return "\n".join(lines)
