# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Alertes et rapport de la semaine sur Discord (décision D154) : ce qui part tout seul, quand, et une seule fois.

Deux alertes, chacune sur le webhook de son sujet, si tu les actives dans l'onglet Réglages :

- Powerplay : les systèmes de ta puissance à défendre avant le tick (section « À défendre avant le tick » de l'onglet
  Stratégie, menaces mesurées seulement ; « À vérifier sur place » n'alerte jamais), à partir de la gravité choisie.
  Une alerte par système et par cycle ; une autre si l'urgence s'aggrave
  (élevée puis critique), ou si elle revient après s'être éteinte six heures ; un rappel tant qu'elle dure, si tu le
  demandes.
- BGS : une rivale qui se rapproche de la faction suivie à moins de N points d'influence, l'écart s'étant resserré sur
  les derniers jours (`strategy.approaches`). Pas de nouvel envoi avant le délai choisi, sauf si l'écart passe sous
  5 points ou si elle passe devant.

Le rapport de la semaine : un message par webhook, publié une fois puis réécrit toutes les N heures, et une dernière
fois juste avant le tick du jeudi. Un webhook ne sait pas épingler : tu l'épingles une fois dans Discord, et il reste
le même message. Au tick, le rapport final de la semaine finie part en nouveau message et le message épinglé passe
à la semaine qui commence.

Each bot uses its own Discord settings and the player profile for alerts, reports and digests.
In restricted mode both bots watch systems controlled by the messages faction. Powerplay also
includes squadron targets beyond its radius. The usual ordering and severity rules still apply.
Strategy filters and personal targets never affect the scope. Distances and merit rates stay local.
The window checks for alerts while Emerit is open. Automatic sends require a linked channel,
an enabled option and online mode. Changing the territory setting updates the existing report
on the next scheduled pass.

Chaque salon a sa langue (`webhook_language`) : un passage calcule un seul
instantané et rend les messages de chaque salon dans la sienne, avec les termes du client de cette langue. Le rapport
épinglé garde la langue de sa dernière version (`ReportState.language`) : une langue changée le réécrit (le même
message, l'épingle reste), et le rapport final d'une semaine part dans la langue de cette semaine.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from emerit import i18n, share, strategy
from emerit.candidates import _reference_position
from emerit.i18n import N_, Lang
from emerit.net import HttpClient, HttpError, NetworkDisabled, NotAllowed
from emerit.powerplay import cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.rules import GameRules
from emerit.storage import repo, usage

SETTINGS_META_KEY = "share:auto"
REPORT_META_KEYS = {"powerplay": "share:report:powerplay", "bgs": "share:report:bgs"}
ALERT_KINDS = {"powerplay": "defense", "bgs": "approach", "bgs_conflict": "conflict"}
SEVERITY_LEVELS = {"élevée": 1, "critique": 2}
# choix offerts dans la fenêtre
MIN_SEVERITIES = ("élevée", "critique")
REMIND_HOURS = (0, 6, 12, 24)
QUIET_HOURS = (12, 24, 48, 72, 168)
TREND_DAYS = (1, 2, 3, 5, 7)
REPORT_HOURS = (1, 2, 3, 6, 12, 24)
GAP_POINTS = range(2, 31)
# le périmètre propre des envois (décision 8) : les rayons de l'écran Stratégie, sans en dépendre ; le centre, ton point
# de départ (`profile.departure`) ou un système fixe ; un nom saisi (système fixe, faction) tient en NAME_MAX caractères
RADIUS_CHOICES = strategy.RADIUS_CHOICES
CENTER_DEPARTURE, CENTER_SYSTEM = "departure", "system"
CENTERS = (CENTER_DEPARTURE, CENTER_SYSTEM)
NAME_MAX = 100
ORIGIN_FIXED = "fixe"  # l'origine d'un centre fixe, à côté de celles du départ (« choisi », « commandant », « profil »)
REARM_HOURS = 6.0  # une urgence Powerplay éteinte depuis six heures qui revient est une nouvelle attaque
FINAL_MINUTES = 20  # le rapport est réécrit une dernière fois dans les vingt minutes qui précèdent le tick
PP_SECTIONS = ("defend_now", "verify_now", "attack_now", "acquire_now", "defend_later", "attack_later")
# seule section qui alerte : « À vérifier sur place » (une chute projetée sans mesure récente) ne part jamais seule
ALERT_SECTION = "defend_now"
IDLE = N_("rien d'activé")
# les textes d'état d'un passage, que la fenêtre montre dans sa langue (`Outcome.summary`)
SENT_WORDS = N_("alerte {0} : {1}")
REPORT_WORDS = N_("rapport {0} : {1}")
ERROR_WORDS = N_("{0} : {1}")
REPORT_ERROR_WORDS = N_("rapport : {0}")
NOTHING_WORDS = N_("rien à envoyer")
SEPARATOR = N_(" ; ")
# ce qui est arrivé au rapport, par l'action que `report_due` attend (sa clé, jamais montrée)
DONE_WORDS = {
    "publication": N_("publié, à épingler dans Discord"),
    "mise à jour": N_("réécrit"),
    "nouvelle semaine": N_("passé à la nouvelle semaine"),
    "final": N_("rapport final de la semaine publié, rapport passé à la suivante"),
    "gone": N_("message supprimé dans Discord : rapport publié de nouveau, à épingler"),
}
QUIET_SUMMARIES = (IDLE, "rien à envoyer")  # passages sans envoi : la fenêtre ne les annonce pas


# --- réglages ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PowerplayAuto:
    """Automatismes du webhook Powerplay : alertes de défense, rapport de la semaine."""

    alerts: bool = False
    min_severity: str = "élevée"  # « élevée » : critiques et élevées ; « critique » : critiques seulement
    remind_hours: int = 0  # rappel tant que l'urgence dure (0 : jamais, une alerte par cycle)
    # le périmètre propre de ce qui part (décision 8), pour les alertes, le rapport et la synthèse de ce webhook : le
    # rayon (AL, parmi `RADIUS_CHOICES` ; None : partout) autour du centre (ton point de départ, ou le
    # système fixe `center_system`), et la fenêtre qui mesure la sape récente (None : celle des règles,
    # `[strategy] default_window_hours`). L'ancienne portée (`reach`) passe au rayon par la migration 38
    radius_ly: float | None = None
    center: str = CENTER_DEPARTURE
    center_system: str = ""
    window_hours: int | None = None
    # puissances visées par la synthèse et le rapport (D157) : aucune, tour d'horizon de toutes les opportunités
    powers: tuple[str, ...] = ()
    squad_section: bool = True  # section « Cibles de l'escadron » (les autres cibles portent leur ★ ailleurs)
    report: bool = False
    report_hours: int = 3
    recap: bool = True  # rapport final de la semaine en nouveau message au tick
    controlled_only: bool = True  # Include squadron targets as well, even beyond the radius.


@dataclass(frozen=True, slots=True)
class BgsAuto:
    """Automatismes du webhook BGS : alertes d'approche, rapport de la semaine de la faction des messages."""

    alerts: bool = False
    # la faction des messages (décision 8) : celle des approches, du rapport BGS et des avertissements de juridiction
    # des cartes Powerplay ; vide : celle de ton escadron (`squadron:faction`), résolue à l'usage
    faction: str = ""
    gap_points: int = 10  # une rivale à moins de tant de points d'influence
    trend_days: int = 3  # l'écart doit s'être resserré sur tant de jours
    quiet_hours: int = 72  # pas de nouvel envoi pour la même rivale avant ce délai (sauf aggravation)
    where: str = "lead"  # Wider scope only, for influence approach alerts.
    report: bool = False
    report_hours: int = 6
    recap: bool = True
    conflicts: bool = False
    controlled_only: bool = True

    @property
    def gap(self) -> float:
        return self.gap_points / 100.0


Settings = dict[str, PowerplayAuto | BgsAuto]


def _flag(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _choice(value: Any, allowed: Sequence[Any], default: Any) -> Any:
    if isinstance(value, bool) or value not in allowed:
        return default
    return value


def _name(value: Any) -> str | None:
    """Un nom saisi (système fixe, faction), espaces réduits ; None s'il n'en est pas un ou dépasse NAME_MAX."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text if len(text) <= NAME_MAX else None


def _window(value: Any, windows: Collection[int] | None) -> int | None | bool:
    """Une fenêtre de mesure : None (celle des règles), ou des heures parmi `windows` (toute durée entière positive
    sans les règles : elle se valide alors à l'usage, `discord_scope`) ; False si elle est refusée."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0 or not float(value).is_integer():
        return False
    hours = int(value)
    return hours if windows is None or hours in windows else False


def parse_kind(
    kind: str,
    data: Any,
    *,
    strict: bool = False,
    known_powers: Collection[str] | None = None,
    windows: Collection[int] | None = None,
) -> PowerplayAuto | BgsAuto:
    """Réglages d'un sujet ; une valeur hors des choix prend sa valeur par défaut, ou lève ValueError (`strict`).
    `known_powers` : les puissances qu'on peut viser (toutes, sinon) ; `windows` : les fenêtres permises
    (`[strategy] windows_hours` des règles ; sans elles, la fenêtre se valide à l'usage). Refusés : un rayon hors de
    `RADIUS_CHOICES`, une fenêtre hors des règles, un système fixe sans nom, un nom de plus de NAME_MAX caractères.
    Les clés inconnues (l'ancienne `reach`) sont ignorées : seuls les champs de la classe se lisent."""
    base: PowerplayAuto | BgsAuto
    if kind == "powerplay":
        base = PowerplayAuto()
        allowed: dict[str, Sequence[Any]] = {
            "min_severity": MIN_SEVERITIES,
            "remind_hours": REMIND_HOURS,
            "report_hours": REPORT_HOURS,
            "radius_ly": RADIUS_CHOICES,
            "center": CENTERS,
        }
    elif kind == "bgs":
        base = BgsAuto()
        allowed = {
            "gap_points": GAP_POINTS,
            "trend_days": TREND_DAYS,
            "quiet_hours": QUIET_HOURS,
            "where": ("lead", "all"),
            "report_hours": REPORT_HOURS,
        }
    else:
        raise ValueError(f"sujet inconnu : {kind}")
    data = data if isinstance(data, Mapping) else {}
    values: dict[str, Any] = {}
    if kind == "powerplay" and "powers" in data:
        raw = data["powers"]
        listed = [p for p in raw if isinstance(p, str)] if isinstance(raw, list | tuple) else []
        kept = sorted({p for p in listed if known_powers is None or p in known_powers})
        if strict and (not isinstance(raw, list | tuple) or len(kept) != len(set(raw))):
            raise ValueError(f"powers : valeur refusée ({raw!r})")
        values["powers"] = tuple(kept)
    for name, default in asdict(base).items():
        if name not in data or name == "powers":
            continue
        value = data[name]
        if name in ("center_system", "faction"):
            text = _name(value)
            refused, kept = text is None, default if text is None else text
        elif name == "window_hours":
            hours = _window(value, windows)
            refused, kept = hours is False, default if hours is False else hours
        else:
            kept = _flag(value, default) if isinstance(default, bool) else _choice(value, allowed[name], default)
            refused = kept != value
            if name == "radius_ly" and kept is not None:
                kept = float(kept)
        if strict and refused:
            raise ValueError(f"{name} : valeur refusée ({value!r})")
        values[name] = kept
    chosen = replace(base, **values)
    if isinstance(chosen, PowerplayAuto) and chosen.center == CENTER_SYSTEM and not chosen.center_system:
        if strict:
            raise ValueError("center : un système fixe demande son nom")
        chosen = replace(chosen, center=CENTER_DEPARTURE)  # sans nom, le centre reprend ton point de départ
    return chosen


def load_settings(raw: str | None, *, windows: Collection[int] | None = None, linked: Collection[str] = ()) -> Settings:
    """Réglages mémorisés (méta `share:auto`) ; tout est désactivé par défaut. `windows` : les fenêtres des règles ;
    une fenêtre gardée hors d'elles se lit alors comme celle par défaut (None), celle qui s'applique (`discord_scope`)
    et que la fenêtre montre."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    settings: Settings = {}
    for kind in share.KINDS:
        saved = data.get(kind)
        current = parse_kind(kind, saved, windows=windows)
        # Older versions wrote both cards together. An untouched, unlinked sibling
        # with only factory defaults is still a new bot.
        if not isinstance(saved, Mapping) or "controlled_only" not in saved:
            if kind in linked or current != type(current)():
                current = replace(current, controlled_only=False)
        settings[kind] = current
    return settings


def dump_settings(settings: Mapping[str, PowerplayAuto | BgsAuto]) -> str:
    return json.dumps({kind: asdict(value) for kind, value in settings.items()}, ensure_ascii=False, sort_keys=True)


def read_settings(conn: sqlite3.Connection, *, windows: Collection[int] | None = None) -> Settings:
    keys = {share.WEBHOOK_META_KEYS[kind]: kind for kind in share.KINDS}
    linked = {
        keys[row[0]] for row in conn.execute("SELECT key FROM meta WHERE key IN (?, ?) AND value <> ''", tuple(keys))
    }
    return load_settings(repo.get_meta(conn, SETTINGS_META_KEY), windows=windows, linked=linked)


def remember_bot_scope(conn: sqlite3.Connection, kind: str) -> None:
    """Persist the inferred scope before linking, replacing or removing a legacy channel."""
    if kind not in share.KINDS:
        return
    raw = repo.get_meta(conn, SETTINGS_META_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    previous = data.get(kind)
    card = previous if isinstance(previous, dict) else {}
    if "controlled_only" not in card:
        data[kind] = {**card, "controlled_only": read_settings(conn)[kind].controlled_only}
        repo.set_meta(conn, SETTINGS_META_KEY, json.dumps(data, ensure_ascii=False, sort_keys=True))


# --- quand une alerte part -------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Policy:
    """Quand renvoyer une alerte déjà partie : jamais au même niveau, sauf nouveau cycle (Powerplay), rappel tant
    qu'elle dure, ou retour après extinction (passé `rearm_hours` depuis l'extinction et `quiet_hours` depuis
    l'envoi)."""

    per_cycle: bool
    remind_hours: float
    quiet_hours: float
    rearm_hours: float


def policy(kind: str, config: PowerplayAuto | BgsAuto) -> Policy:
    if isinstance(config, PowerplayAuto):
        return Policy(per_cycle=True, remind_hours=config.remind_hours, quiet_hours=0.0, rearm_hours=REARM_HOURS)
    return Policy(per_cycle=False, remind_hours=config.quiet_hours, quiet_hours=config.quiet_hours, rearm_hours=0.0)


@dataclass(slots=True)
class Alert:
    """Une alerte qui tient à ce passage ; `data` porte de quoi écrire son message (la carte, ou l'approche)."""

    key: str
    address: int | None
    label: str
    headline: str
    level: int
    cycle: int | None
    data: dict[str, Any] = field(default_factory=dict)
    reason: str = ""  # nouvelle, aggravation, rappel : une fois décidé qu'elle part
    previous: int = 0  # niveau du dernier envoi

    def message_data(self) -> dict[str, Any]:
        return {**self.data, "reason": self.reason, "previous": self.previous}


def _hours(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 3600.0


def decide(row: Mapping[str, Any] | None, alert: Alert, rule: Policy, now: datetime) -> str | None:
    """Pourquoi l'alerte part à ce passage (« nouvelle », « aggravation », « rappel »), ou None si elle est déjà
    partie. `row` : ce qu'en garde `share_alerts` (None si elle n'a jamais été vue)."""
    if row is None or not row["notified_at"]:
        return "nouvelle"
    notified = parse_timestamp(str(row["notified_at"]))
    if alert.level > int(row["level"] or 0):
        return "aggravation"
    if rule.per_cycle and alert.cycle is not None and row["cycle_id"] != alert.cycle:
        return "nouvelle"
    if row["active"]:
        return "rappel" if rule.remind_hours and _hours(now, notified) >= rule.remind_hours else None
    cleared = parse_timestamp(str(row["cleared_at"])) if row["cleared_at"] else notified
    if _hours(now, cleared) < rule.rearm_hours or _hours(now, notified) < rule.quiet_hours:
        return None
    return "nouvelle"


def pending(conn: sqlite3.Connection, kind: str, current: Sequence[Alert], rule: Policy, now: datetime) -> list[Alert]:
    """Les alertes de `current` qui doivent partir maintenant, leur raison posée."""
    rows = {str(row["alert_key"]): row for row in repo.share_alerts(conn, ALERT_KINDS[kind])}
    out: list[Alert] = []
    for alert in current:
        row = rows.get(alert.key)
        reason = decide(row, alert, rule, now)
        if reason is None:
            continue
        alert.reason = reason
        alert.previous = int(row["level"] or 0) if row is not None and row["notified_at"] else 0
        if kind == "bgs_conflict":
            alert.data["phase_advanced"] = (
                reason == "aggravation" and alert.previous in (1, 2) and alert.level in (3, 4)
            )
            alert.data["severity_increased"] = (
                reason == "aggravation" and alert.previous in (1, 3) and alert.level in (2, 4)
            )
        out.append(alert)
    return out


def record(
    conn: sqlite3.Connection,
    kind: str,
    current: Sequence[Alert],
    sent: Sequence[Alert],
    now: datetime,
    *,
    pending_ids: frozenset[int] = frozenset(),
) -> None:
    """Garde ce passage (dans la transaction de l'appelant) : les alertes qui tiennent, celles parties à l'instant, et
    l'extinction des autres."""
    moment = iso_utc(now)
    table = ALERT_KINDS[kind]
    gone = {alert.key for alert in sent}
    inactive = {str(row["alert_key"]) for row in repo.share_alerts(conn, table) if not row["active"]}
    for alert in current:
        notified = alert.key in gone
        # A rearmed alert must remain eligible until its own batch is confirmed.
        if not notified and id(alert) in pending_ids and alert.key in inactive:
            continue
        repo.upsert_share_alert(
            conn,
            table,
            alert.key,
            system_address=alert.address,
            label=alert.label,
            headline=alert.headline,
            seen_at=moment,
            level=alert.level if notified else None,
            cycle=alert.cycle if notified else None,
        )
    if kind != "bgs_conflict":
        repo.clear_share_alerts(conn, table, {alert.key for alert in current}, moment)


# --- le périmètre de ce qui part (décision 8) ----------------------------------------------------------------------


Resolve = Callable[[sqlite3.Connection, str], str | None]


@dataclass(frozen=True, slots=True)
class Scope:
    """Use Discord settings and the player profile for automatic messages and digests.

    Public preferences exclude personal targets. The restricted Powerplay watch adds
    squadron targets regardless of radius. The BGS bot uses its own territory setting.
    The rest supplies the Settings explanation and previews."""

    prefs: strategy.Prefs
    radius: float | None = None
    squad: frozenset[int] = frozenset()
    center: str = ""  # le nom du centre (vide : aucun connu)
    origin: str = ""  # « choisi », « commandant », « profil » (ton point de départ) ou « fixe » (`ORIGIN_FIXED`)
    known: bool = False  # les coordonnées du centre sont connues
    faction_typed: str = ""  # la faction saisie dans la carte BGS ; vide : celle de ton escadron
    faction_name: str = ""  # le nom d'où part la faction : la saisie, sinon celle de ton escadron (vide : aucune)
    pp_controlled_only: bool = True
    bgs_controlled_only: bool = True

    def info(self) -> dict[str, Any]:
        """Ce que la phrase en clair dit du périmètre (`present.discord_scope_text`), sérialisable."""
        return {
            "power": self.prefs.power,
            "radius_ly": self.radius,
            "center": self.center,
            "origin": self.origin,
            "known": self.known,
            "window_hours": self.prefs.window_hours,
            "powers": sorted(self.prefs.target_powers),
            "faction_typed": self.faction_typed,
            "faction_name": self.faction_name,
            "faction": self.prefs.faction,
            "pp_controlled_only": self.pp_controlled_only,
            "bgs_controlled_only": self.bgs_controlled_only,
        }


def discord_faction(
    conn: sqlite3.Connection, config: BgsAuto | None = None, resolve: Resolve = strategy.resolve_faction
) -> tuple[str, str | None]:
    """(nom d'où elle part, nom résolu) de la faction des messages : celle saisie dans la carte BGS, sinon celle de
    ton escadron ; le nom exact d'une faction connue localement (`strategy.resolve_faction`), ou None."""
    bgs = config if config is not None else read_settings(conn)["bgs"]
    assert isinstance(bgs, BgsAuto)
    named = bgs.faction.strip() or (repo.get_meta(conn, repo.SQUADRON_META_KEYS["faction"]) or "").strip()
    return named, (resolve(conn, named) if named else None)


def discord_scope(
    conn: sqlite3.Connection,
    rules: GameRules,
    power: str,
    config: Mapping[str, PowerplayAuto | BgsAuto],
    *,
    departure: tuple[str, str],
    resolve: Resolve = strategy.resolve_faction,
) -> Scope:
    """Le périmètre des envois Discord. `departure` : ton point de départ et son origine (`profile.departure`, le même
    calcul pour la fenêtre et la ligne de commande) ; `resolve` : la résolution d'un nom de faction (le moteur y met
    son cache). La fenêtre se valide contre les règles : hors d'elles, celle par défaut."""
    pp, bgs = config["powerplay"], config["bgs"]
    assert isinstance(pp, PowerplayAuto) and isinstance(bgs, BgsAuto)
    if pp.center == CENTER_SYSTEM and pp.center_system:
        center, origin = pp.center_system, ORIGIN_FIXED
    else:
        center, origin = departure
    position = _reference_position(conn, center) if center else None
    named, faction = discord_faction(conn, bgs, resolve)
    strategy_rules = rules.strategy
    window = pp.window_hours if pp.window_hours in strategy_rules.windows_hours else strategy_rules.default_window_hours
    squad = frozenset(address for address, kind in repo.target_systems(conn).items() if kind == "squad")
    prefs = strategy.Prefs(
        power=power,
        faction=faction,
        target_powers=frozenset(pp.powers),
        radius_ly=None,
        window_hours=int(window),
        reference=position,
        reference_name=center,
    )
    return Scope(
        prefs=prefs,
        radius=pp.radius_ly,
        squad=squad,
        center=center,
        origin=origin,
        known=position is not None,
        faction_typed=bgs.faction.strip(),
        faction_name=named,
        pp_controlled_only=pp.controlled_only,
        bgs_controlled_only=bgs.controlled_only,
    )


# --- ce que voient les envois automatiques -----------------------------------------------------------------------


def within(view: Mapping[str, Any], radius_ly: float | None) -> dict[str, Any]:
    """Le tableau de bord réduit, pour ses sections Powerplay, aux cartes du rayon (une distance inconnue reste)."""
    if radius_ly is None:
        return dict(view)
    sections = []
    for section in view.get("sections") or []:
        if section.get("key") in PP_SECTIONS:
            cards = [
                card
                for card in section.get("cards") or []
                if card.get("distance_ly") is None or float(card["distance_ly"]) <= radius_ly
            ]
            section = {**section, "cards": cards}
        sections.append(section)
    return {**view, "sections": sections}


def defense_alerts(view: Mapping[str, Any], config: PowerplayAuto) -> list[Alert]:
    """Systèmes de ta puissance à défendre avant le tick, à partir de la gravité choisie : des menaces mesurées
    seulement, jamais une carte « À vérifier sur place »."""
    floor = SEVERITY_LEVELS[config.min_severity]
    cycle = int(view["cycle"]["cycle"])
    out: list[Alert] = []
    for section in view.get("sections") or []:
        if section.get("key") != ALERT_SECTION:
            continue
        for card in section.get("cards") or []:
            level = SEVERITY_LEVELS.get(str(card.get("severity")), 0)
            if level < floor:
                continue
            out.append(
                Alert(
                    key=str(card["address"]),
                    address=int(card["address"]),
                    label=str(card["name"]),
                    headline=str(card["headline"]),
                    level=level,
                    cycle=cycle,
                    data=dict(card),
                )
            )
    out.sort(key=lambda alert: (-alert.level, -float(alert.data.get("priority") or 0.0)))
    return out


def approach_alerts(entries: Sequence[Mapping[str, Any]]) -> list[Alert]:
    """Les approches en alertes ; leur titre, gardé dans la mémoire des alertes, en français (comme celui d'une carte,
    `str()` de son message)."""
    return [
        Alert(
            key=str(entry["key"]),
            address=int(entry["address"]),
            label=f"{entry['name']} · {entry['rival']}",
            headline=share.approach_line(entry, share.FRENCH),
            level=int(entry["level"]),
            cycle=None,
            data=dict(entry),
        )
        for entry in entries
    ]


def conflict_alerts(view: Mapping[str, Any]) -> list[Alert]:
    """Project canonical paired facts, with a delivery rank distinct from severity."""
    found: dict[str, Alert] = {}
    moments: dict[str, datetime | None] = {}
    for row in view.get("bgs_conflicts") or []:
        if not isinstance(row, Mapping):
            continue
        address, faction, rival = row.get("address"), row.get("faction"), row.get("rival")
        state, severity = row.get("status"), row.get("severity")
        if (
            type(address) is not int
            or address <= 0
            or type(faction) is not str
            or type(rival) is not str
            or not faction.strip()
            or not rival.strip()
            or type(state) is not str
            or type(severity) is not str
            or state not in ("pending", "active")
            or severity not in SEVERITY_LEVELS
        ):
            continue
        war = row.get("war_type")
        if war is not None and (type(war) is not str or war not in ("war", "civilwar", "election")):
            continue
        key = json.dumps(
            [address, strategy.faction_key(faction), strategy.faction_key(rival), war],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        data = {
            "category": "conflict",
            "address": address,
            "name": row.get("name") if type(row.get("name")) is str else str(address),
            "faction": faction,
            "rival": rival,
            "war_type": war,
            "status": state,
            "severity": severity,
            "observed_at": row.get("observed_at") if type(row.get("observed_at")) is str else None,
        }
        for name in ("won_days", "lost_days"):
            value = row.get(name)
            data[name] = value if type(value) is int and value >= 0 else None
        for name in ("stake", "rival_stake"):
            data[name] = row.get(name) if type(row.get(name)) is str else None
        alert = Alert(
            key=key,
            address=address,
            label=f"{data['name']} · {faction} / {rival}",
            headline="",
            level=(2 if state == "active" else 0) + SEVERITY_LEVELS[severity],
            cycle=None,
            data=data,
        )
        previous = found.get(key)
        try:
            moment = parse_timestamp(data["observed_at"]) if data["observed_at"] is not None else None
        except (ValueError, TypeError, OverflowError):
            moment = None
            data["observed_at"] = None
        previous_moment = moments.get(key)
        if previous is None or (moment is not None and (previous_moment is None or moment > previous_moment)):
            found[key] = alert
            moments[key] = moment
    return sorted(found.values(), key=lambda alert: (-alert.level, alert.label, alert.key))


def tick_rows(conn: sqlite3.Connection, rules: GameRules, prefs: strategy.Prefs, now: datetime) -> list[dict[str, Any]]:
    """Les changements d'état projetés au tick (page « Au tick » de l'onglet), sans les distances, par leurs clés : la
    puissance (None : inoccupé), l'état, le changement et son état d'arrivée ou son vainqueur. Le
    rapport Powerplay les dit dans sa langue (`share._tick_lines`), jamais avec le texte de la page."""
    return _public_tick_rows(strategy.table(conn, rules, prefs, "tick", now))


def _public_tick_rows(table: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "address": row["address"],
            "name": row["cells"][0][0],
            "power": row.get("power"),
            "state_key": row.get("state_key"),
            "change_key": row.get("change_key"),
            "to_state": row.get("to_state"),
            "leader": row.get("leader"),
            "order": row["order"],
        }
        for row in table["rows"]
    ]


@dataclass(slots=True)
class Snapshot:
    """Ce que voient les envois automatiques à un instant : tableau de bord public, alertes, pages des rapports."""

    view: dict[str, Any]
    pp_view: dict[str, Any]
    defense: list[Alert] = field(default_factory=list)
    approach: list[Alert] = field(default_factory=list)
    approaches: list[dict[str, Any]] = field(default_factory=list)
    tick_rows: list[dict[str, Any]] = field(default_factory=list)
    faction_rows: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[Alert] = field(default_factory=list)


def snapshot(
    conn: sqlite3.Connection,
    rules: GameRules,
    scope: Scope,
    config: Mapping[str, PowerplayAuto | BgsAuto],
    now: datetime,
    *,
    alerts: frozenset[str] = frozenset(share.KINDS),
    reports: frozenset[str] = frozenset(),
    targets: bool = False,
    history: strategy.PastCycleHistory | None = None,
) -> Snapshot:
    """Calcule ce qu'il faut pour les alertes (`alerts`) et les rapports (`reports`) demandés, sur le périmètre
    Discord (`scope`) : une à quelques secondes."""
    pp, bgs = config["powerplay"], config["bgs"]
    assert isinstance(pp, PowerplayAuto) and isinstance(bgs, BgsAuto)
    base = scope.prefs
    radius = scope.radius
    watch = strategy.PowerplayWatch(scope.squad, radius) if pp.controlled_only else None
    squad = sorted(scope.squad) if pp.squad_section and (targets or "powerplay" in reports) else []
    # Resolve control for cards, conflicts, trends and report rows at the same instant.
    with repo.fleet_read_snapshot(conn):
        view, tick = strategy.report_tables(
            conn,
            rules,
            base,
            now,
            radius=radius if watch is None else None,
            include_tick="powerplay" in reports,
            report_targets=squad,
            controlled_only=bgs.controlled_only,
            pp_watch=watch,
            history=history,
        )
        view["squad_systems"] = sorted(scope.squad)  # la ★, même dans une alerte
        view["focus_powers"] = sorted(pp.powers)
        snap = Snapshot(view=view, pp_view=within(view, radius if watch is None else None))
        snap.defense = defense_alerts(snap.pp_view, pp)
        if base.faction and ("bgs" in alerts or "bgs" in reports):
            snap.approaches = strategy.approaches(
                conn,
                rules,
                base.faction,
                now,
                gap=bgs.gap,
                trend_days=bgs.trend_days,
                where="controlled" if bgs.controlled_only else bgs.where,
            )
            snap.approach = approach_alerts(snap.approaches)
            if bgs.conflicts:
                snap.conflicts = conflict_alerts(view)
        if tick is not None:
            snap.tick_rows = _public_tick_rows(tick)
        if "bgs" in reports:
            snap.faction_rows = strategy.faction_rows(conn, rules, base, now, controlled_only=bgs.controlled_only)
        return snap


def webhook_language(conn: sqlite3.Connection, kind: str) -> str:
    """Resolve the channel language from its preference, then the game client, the saved UI and the default."""
    stored = stored_language(conn, kind)
    if stored is not None:
        return stored
    return default_channel_language(conn, game_language(conn))


def default_channel_language(conn: sqlite3.Connection, game: str | None) -> str:
    """Resolve the game or saved interface fallback identically for delivery and Settings."""
    return game or i18n.choose(repo.get_meta(conn, f"ui:{i18n.LANGUAGE_KEY}"))


def game_language(conn: sqlite3.Connection) -> str | None:
    """La langue de ton client de jeu, « fr » ou « en », lue dans l'en-tête de ton dernier journal (D226) ; None sans
    journal lu, ou pour une langue du jeu qu'Emerit ne parle pas."""
    return i18n.game_language(repo.journal_language(conn))


def stored_language(conn: sqlite3.Connection, kind: str) -> str | None:
    """La langue gardée d'un salon, ou None (aucune, ou illisible)."""
    found = i18n.normalize(repo.get_meta(conn, share.LANGUAGE_META_KEYS[kind]))
    return found if found in i18n.LANGUAGES else None


def channel_lang(conn: sqlite3.Connection, kind: str) -> Lang:
    """La `Lang` des messages d'un salon (`webhook_language`)."""
    return share.channel_lang(kind, webhook_language(conn, kind))


def alert_message(kind: str, alerts: Sequence[Alert], snap: Snapshot, now: datetime, *, lang: Lang) -> dict[str, Any]:
    data = [alert.message_data() for alert in alerts]
    if kind == "powerplay":
        return share.defense_alert(data, snap.pp_view, now, lang=lang)
    return share.bgs_alert(data, now, lang=lang)


@dataclass(frozen=True, slots=True)
class AlertBatch:
    """A final Discord payload and precisely the alert observations it represents."""

    alerts: tuple[Alert, ...]
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AlertPlan:
    batches: tuple[AlertBatch, ...]
    refused: tuple[Alert, ...]


def _alert_units(kind: str, chosen: Sequence[Alert]) -> list[tuple[Alert, ...]]:
    """Preserve public family ordering while keeping each approach rival visible."""
    if kind == "powerplay":
        return [(alert,) for alert in chosen]
    conflicts = [alert for alert in chosen if alert.data.get("category") == "conflict"]
    pairs = [(alert, alert.message_data()) for alert in chosen if alert.data.get("category") != "conflict"]
    owners = {id(data): alert for alert, data in pairs}
    groups = share.approach_groups([data for _, data in pairs])
    approaches = [
        tuple(owners[id(data)] for data in group[start : start + 6])
        for group in groups
        for start in range(0, len(group), 6)
    ]
    units: list[tuple[Alert, ...]] = []
    for index in range(max(len(conflicts), len(approaches))):
        if index < len(conflicts):
            units.append((conflicts[index],))
        if index < len(approaches):
            units.append(approaches[index])
    return units


def _complete_alert_payload(
    kind: str, chosen: Sequence[Alert], snap: Snapshot, now: datetime, lang: Lang
) -> dict[str, Any] | None:
    """Admit a payload only if fitting preserved each alert's identifying embed."""
    data = [alert.message_data() for alert in chosen]
    if kind == "powerplay":
        if len(data) > share.DETAILED_ALERTS:
            return None
        squad = share._squad(snap.pp_view)
        expected = [share._defense_embed(item, squad, lang) for item in data]
    else:
        conflicts = [item for item in data if item.get("category") == "conflict"]
        # _conflict_embed clips these identities before _payload sees them.
        # They cannot be treated as represented if a name was already lost.
        if any(
            not isinstance(item.get(key), str) or share._clip(item[key], 160) != item[key]
            for item in conflicts
            for key in ("name", "faction", "rival")
        ):
            return None
        groups = share.approach_groups([item for item in data if item.get("category") != "conflict"])
        if any(len(group) > 6 for group in groups) or len(conflicts) + len(groups) > share.DETAILED_ALERTS:
            return None
        expected = []
        for index in range(max(len(conflicts), len(groups))):
            if index < len(conflicts):
                expected.append(share._conflict_embed(conflicts[index], now, lang))
            if index < len(groups):
                expected.append(share._approach_embed(groups[index], now, lang))
    payload = alert_message(kind, chosen, snap, now, lang=lang)
    actual = payload.get("embeds") or []
    # Discord displays only the first embed with a given URL in one message.
    urls = [embed.get("url") for embed in actual if embed.get("url")]
    if len(urls) != len(set(urls)):
        return None

    # Compare the builders' structured output, not translated text searched in
    # stored prose. A removed or clipped identity must never be marked sent.
    def expected_fields(embed: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                **item,
                "name": share._clip(item["name"], share.LIMITS["name"]),
                "value": share._clip(item["value"] or "-", share.LIMITS["value"]),
            }
            for item in (embed.get("fields") or [])[: share.LIMITS["fields"]]
        ]

    if len(actual) != len(expected) or any(
        received.get("title") != original.get("title")
        or received.get("description") != original.get("description")
        or (received.get("fields") or []) != expected_fields(original)
        for received, original in zip(actual, expected, strict=True)
    ):
        return None
    return payload


def alert_batch_plan(kind: str, chosen: Sequence[Alert], snap: Snapshot, now: datetime, *, lang: Lang) -> AlertPlan:
    """Partition alerts and report identities that cannot be represented safely."""
    units = _alert_units(kind, chosen)
    result: list[AlertBatch] = []
    refused: list[Alert] = []
    current: list[Alert] = []
    payload: dict[str, Any] | None = None
    index = 0
    while index < len(units):
        unit = units[index]
        # Two chunks of the same system would be regrouped by the BGS builder
        # and would again hide rivals after its sixth line.
        repeat = (
            kind == "bgs"
            and unit[0].data.get("category") != "conflict"
            and any(item.data.get("category") != "conflict" and item.address == unit[0].address for item in current)
        )
        trial = None if repeat else _complete_alert_payload(kind, [*current, *unit], snap, now, lang)
        if trial is None and current:
            assert payload is not None
            result.append(AlertBatch(tuple(current), payload))
            current = []
            trial = _complete_alert_payload(kind, unit, snap, now, lang)
        if trial is None and len(unit) > 1:
            middle = len(unit) // 2
            units[index : index + 1] = [unit[:middle], unit[middle:]]
            continue
        if trial is None:
            refused.extend(unit)
            index += 1
            continue
        current.extend(unit)
        payload = trial
        index += 1
    if current:
        assert payload is not None
        result.append(AlertBatch(tuple(current), payload))
    return AlertPlan(tuple(result), tuple(refused))


def alert_batches(kind: str, chosen: Sequence[Alert], snap: Snapshot, now: datetime, *, lang: Lang) -> list[AlertBatch]:
    """Return complete batches, refusing a caller that cannot handle omissions."""
    plan = alert_batch_plan(kind, chosen, snap, now, lang=lang)
    if plan.refused:
        raise share.ShareError(N_("Une alerte est trop longue pour être envoyée sans perdre son identité."))
    return list(plan.batches)


def report_message(
    kind: str, snap: Snapshot, config: PowerplayAuto | BgsAuto, now: datetime, *, lang: Lang
) -> dict[str, Any]:
    if kind == "powerplay":
        return share.powerplay_report(snap.pp_view, snap.tick_rows, now, lang=lang, every_hours=config.report_hours)
    return share.bgs_report(
        snap.view, snap.faction_rows, snap.approaches, now, lang=lang, every_hours=config.report_hours
    )


# --- le rapport épinglé --------------------------------------------------------------------------------------------


def _public_report_attempt(raw: Any, *, decisions: tuple[str | None, ...]) -> dict[str, Any] | None:
    """Expose only validated routing facts, never a stored report payload."""
    if raw is None:
        return None
    raw = raw if isinstance(raw, Mapping) else {}
    attempt_id, when, cycle, webhook_id = (raw.get(key) for key in ("id", "at", "cycle", "webhook_id"))
    try:
        timestamp_valid = type(when) is str and len(when) <= 40 and iso_utc(parse_timestamp(when)) == when
    except (ValueError, TypeError, OverflowError):
        timestamp_valid = False
    decision = raw.get("decision")
    valid = (
        type(attempt_id) is str
        and re.fullmatch(r"[0-9a-f]{32}", attempt_id) is not None
        and timestamp_valid
        and type(cycle) is int
        and 0 <= cycle <= (1 << 31) - 1
        and type(webhook_id) is str
        and re.fullmatch(r"[0-9]{1,20}(?:\?thread_id=[0-9]{1,20})?", webhook_id) is not None
        and decision in decisions
    )
    return (
        {"id": attempt_id, "at": when, "cycle": cycle, "webhook_id": webhook_id, "decision": decision}
        if valid
        else {"invalid": True}
    )


def _report_creation_digest(attempt: Any) -> str | None:
    if not isinstance(attempt, Mapping) or not isinstance(attempt.get("payload"), dict):
        return None
    try:
        identity = {key: attempt.get(key) for key in ("id", "at", "cycle", "webhook_id", "language", "payload")}
        if "controlled_only" in attempt:
            identity["controlled_only"] = attempt["controlled_only"]
        data = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
    except (ValueError, TypeError, UnicodeError):
        return None
    return hashlib.sha256(data).hexdigest() if len(data) <= 256_000 else None


def _public_creation_attempt(raw: Any) -> dict[str, Any] | None:
    exposed = _public_report_attempt(raw, decisions=(None, "absent", "seen"))
    if exposed is None or exposed.get("invalid"):
        return exposed
    if not isinstance(raw, Mapping) or raw.get("language") not in ("fr", "en"):
        return {"invalid": True}
    digest = _report_creation_digest(raw)
    if digest is None or digest != raw.get("payload_digest"):
        return {"invalid": True}
    return exposed


@dataclass(slots=True)
class ReportState:
    """Le message du rapport d'un webhook : son numéro, le webhook qui l'a publié, sa semaine, sa dernière version."""

    message_id: str | None = None
    webhook: str | None = None
    cycle: int | None = None
    posted_at: str | None = None
    updated_at: str | None = None
    pinned: bool | None = None
    error: str | None = None
    last: dict[str, Any] | None = None  # dernière version publiée : le bilan du tick la reprend
    # la langue de cette version (C3) : une autre pour le salon réécrit le message ; le rapport final la garde
    language: str = i18n.SOURCE_LANGUAGE
    final_attempt: dict[str, Any] | None = None
    final_message_id: str | None = None
    final_cycle: int | None = None
    creation_attempt: dict[str, Any] | None = None
    controlled_only: bool = False  # Older stored reports may include unmonitored systems.

    def public(self) -> dict[str, Any]:
        """Ce que la fenêtre en montre (ni le message entier ni le webhook)."""
        return {
            "message_id": self.message_id,
            "cycle": self.cycle,
            "posted_at": self.posted_at,
            "updated_at": self.updated_at,
            "pinned": self.pinned,
            "error": self.error,
            "language": self.language,
            "final_attempt": _public_report_attempt(self.final_attempt, decisions=(None, "absent")),
            "final_message_id": (
                self.final_message_id
                if type(self.final_message_id) is str and re.fullmatch(r"[0-9]{1,20}", self.final_message_id)
                else None
            ),
            "final_cycle": self.final_cycle
            if type(self.final_cycle) is int and 0 <= self.final_cycle <= (1 << 31) - 1
            else None,
            "creation_attempt": _public_creation_attempt(self.creation_attempt),
        }


def load_report(conn: sqlite3.Connection, kind: str) -> ReportState:
    """L'état gardé du rapport d'un webhook ; tolérant : un état d'avant C3, sans langue, était en français."""
    raw = repo.get_meta(conn, REPORT_META_KEYS[kind])
    if raw is None:
        return ReportState()
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, UnicodeError):
        return ReportState(final_attempt={"invalid": True})
    if not isinstance(data, dict):
        return ReportState(final_attempt={"invalid": True})
    known = {entry.name for entry in fields(ReportState)}
    state = ReportState(**{key: value for key, value in data.items() if key in known})
    state.language = i18n.normalize(str(state.language or "")) or i18n.SOURCE_LANGUAGE
    return state


def save_report(conn: sqlite3.Connection, kind: str, state: ReportState) -> None:
    repo.set_meta(conn, REPORT_META_KEYS[kind], json.dumps(asdict(state), ensure_ascii=False))


def report_due(
    state: ReportState,
    config: PowerplayAuto | BgsAuto,
    now: datetime,
    webhook: str,
    language: str = i18n.SOURCE_LANGUAGE,
) -> str | None:
    """Refresh the existing message on the next pass if its language or territory mode changed."""
    if not state.message_id or state.webhook != webhook:
        return "publication"
    cycle = cycle_id(now)
    if state.cycle != cycle:
        return "nouvelle semaine"
    if state.language != language or state.controlled_only != config.controlled_only:
        return "mise à jour"
    try:
        updated = parse_timestamp(str(state.updated_at))
    except ValueError:
        return "mise à jour"
    if now - updated >= timedelta(hours=config.report_hours):
        return "mise à jour"
    final = cycle_start(cycle + 1) - timedelta(minutes=FINAL_MINUTES)
    if now >= final and updated < final:
        return "mise à jour"  # la dernière image de la semaine, celle du bilan
    return None


# --- un passage ----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Outcome:
    sent: dict[str, list[str]] = field(default_factory=dict)  # webhook -> systèmes alertés
    reports: dict[str, str] = field(default_factory=dict)  # webhook -> ce qui est arrivé au rapport
    errors: dict[str, str] = field(default_factory=dict)
    idle: bool = False  # rien d'activé (ou aucun webhook relié)
    message_ids: dict[str, list[str]] = field(default_factory=dict)  # confirmed alert messages, never webhook tokens

    def summary(self, lang: Lang | None = None) -> str:
        """Ce qu'a fait le passage, dans la langue de la fenêtre (un texte d'état, jamais un message)."""
        lang = lang or i18n.interface()
        if self.idle:
            return lang.tr(IDLE)
        parts = []
        for kind, names in self.sent.items():
            parts.append(lang.tr(SENT_WORDS).format(share.kind_label(kind, lang), ", ".join(names)))
        for kind, action in self.reports.items():
            parts.append(lang.tr(REPORT_WORDS).format(share.kind_label(kind, lang), lang.tr(DONE_WORDS[action])))
        for kind, error in self.errors.items():
            parts.append(lang.tr(ERROR_WORDS).format(share.kind_label(kind, lang), error))
        return lang.tr(SEPARATOR).join(parts) or lang.tr(NOTHING_WORDS)


def _transaction(conn: sqlite3.Connection, write: Callable[[], None]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        write()
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _record_families(
    conn: sqlite3.Connection,
    families: Mapping[str, Sequence[Alert]],
    sent_ids: frozenset[int],
    now: datetime,
    pending_ids: frozenset[int],
) -> None:
    for family, current in families.items():
        received = [alert for alert in current if id(alert) in sent_ids]
        record(conn, family, current, received, now, pending_ids=pending_ids)


_memory_alert_guard = threading.Lock()


class _AlertChanged(Exception):
    """The candidate changed between planning and durable reservation."""


class _ReportChanged(Exception):
    """The weekly report changed before its final message could be reserved."""


@contextmanager
def _alert_guard(conn: sqlite3.Connection):
    """Exclude decisions and other senders while a POST is in flight; SQLite is never held for the POST."""
    location = str(conn.execute("PRAGMA database_list").fetchone()[2])
    if not location:
        if not _memory_alert_guard.acquire(blocking=False):
            raise usage.UsageError("Automatic alert is in progress")
        try:
            yield
        finally:
            _memory_alert_guard.release()
    else:
        path = Path(location)
        with usage.Lease(path.with_name(path.name + ".discord-alert"), exclusive=True, timeout=0):
            yield


def resolve_uncertain_alert(conn: sqlite3.Connection, attempt_id: str, *, seen: bool) -> bool:
    """Resolve one held batch within the caller's immediate transaction, without a network request."""
    with _alert_guard(conn):
        return _resolve_uncertain_alert_locked(conn, attempt_id, seen=seen)


def resolve_uncertain_final_report(conn: sqlite3.Connection, kind: str, attempt_id: str, *, seen: bool) -> bool:
    """Resolve a final-report attempt in the caller's transaction without making a request."""
    if kind not in share.KINDS or type(attempt_id) is not str or type(seen) is not bool:
        raise ValueError("Invalid final report decision")
    with _alert_guard(conn):
        state = load_report(conn, kind)
        attempt = state.final_attempt
        if not isinstance(attempt, Mapping) or attempt.get("id") != attempt_id:
            return False
        if seen:
            state.final_cycle = attempt.get("cycle") if type(attempt.get("cycle")) is int else None
            state.final_message_id = None  # The player saw it, but Discord did not return its identifier.
            state.last = None
            state.final_attempt = None
        else:
            state.final_attempt = {**attempt, "decision": "absent"}
        state.error = None
        save_report(conn, kind, state)
        return True


def resolve_uncertain_report_creation(conn: sqlite3.Connection, kind: str, attempt_id: str, *, seen: bool) -> bool:
    """Remember the player's observation without making a Discord request."""
    if kind not in share.KINDS or type(attempt_id) is not str or type(seen) is not bool:
        raise ValueError("Invalid report creation decision")
    with _alert_guard(conn):
        state = load_report(conn, kind)
        attempt = state.creation_attempt
        exposed = _public_creation_attempt(attempt)
        if (
            not exposed
            or exposed.get("invalid")
            or exposed.get("id") != attempt_id
            or exposed.get("decision") == "seen"
        ):
            return False
        assert isinstance(attempt, dict)
        if seen:
            state.message_id = None
            state.webhook = attempt["webhook_id"]
            state.cycle = attempt["cycle"]
            state.posted_at = state.updated_at = attempt["at"]
            state.pinned = None
            state.language = attempt["language"]
            state.last = attempt["payload"]
            state.controlled_only = attempt.get("controlled_only") is True
        state.creation_attempt = {**attempt, "decision": "seen" if seen else "absent"}
        state.error = None
        save_report(conn, kind, state)
        return True


def _resolve_uncertain_alert_locked(conn: sqlite3.Connection, attempt_id: str, *, seen: bool) -> bool:
    rows = [row for row in repo.discord_alert_intents(conn) if row["attempt_id"] == attempt_id]
    if not rows:
        return False
    if seen:
        for row in rows:
            previous = conn.execute(
                "SELECT notified_at FROM share_alerts WHERE kind = ? AND alert_key = ?",
                (row["kind"], row["alert_key"]),
            ).fetchone()
            if previous is not None and previous["notified_at"] and previous["notified_at"] > row["attempted_at"]:
                continue
            if previous is None:
                conn.execute(
                    "INSERT INTO share_alerts (kind, alert_key, system_address, label, headline, level, cycle_id, "
                    "active, first_seen_at, last_seen_at, notified_at, cleared_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, NULL)",
                    (
                        row["kind"],
                        row["alert_key"],
                        row["system_address"],
                        row["label"],
                        row["headline"],
                        row["level"],
                        row["cycle_id"],
                        row["attempted_at"],
                        row["attempted_at"],
                        row["attempted_at"],
                    ),
                )
            else:
                conn.execute(
                    "UPDATE share_alerts SET level = ?, cycle_id = ?, notified_at = ?, "
                    "active = CASE WHEN cleared_at IS NULL OR cleared_at <= ? THEN 1 ELSE active END, "
                    "cleared_at = CASE WHEN cleared_at IS NULL OR cleared_at <= ? THEN NULL ELSE cleared_at END "
                    "WHERE kind = ? AND alert_key = ?",
                    (
                        row["level"],
                        row["cycle_id"],
                        row["attempted_at"],
                        row["attempted_at"],
                        row["attempted_at"],
                        row["kind"],
                        row["alert_key"],
                    ),
                )
    repo.clear_discord_alert_intent(conn, attempt_id)
    return True


def run(
    conn: sqlite3.Connection,
    client: HttpClient,
    rules: GameRules,
    scope: Scope,
    config: Mapping[str, PowerplayAuto | BgsAuto],
    hooks: Mapping[str, str | None],
    now: datetime,
    *,
    force: Collection[str] = frozenset(),
    refresh: Callable[[], tuple[Scope, Mapping[str, PowerplayAuto | BgsAuto], Mapping[str, str | None]]] | None = None,
    admit: Callable[[], bool] | None = None,
    finish: Callable[[str], None] | None = None,
    history: strategy.PastCycleHistory | None = None,
) -> Outcome:
    """Serialize each automatic pass with explicit alert decisions across processes."""
    try:
        with _alert_guard(conn):
            if admit is not None and not admit():
                return Outcome()
            status = "erreur"
            try:
                if refresh is not None:
                    scope, config, hooks = refresh()
                result = _run_guarded(conn, client, rules, scope, config, hooks, now, force=force, history=history)
                status = "erreur" if result.errors else "ok"
                return result
            finally:
                if finish is not None:
                    finish(status)
    except usage.UsageError:
        outcome = Outcome()
        for kind in share.KINDS:
            if hooks.get(kind):
                outcome.errors[kind] = i18n.tr(N_("Une autre opération sur les alertes Discord est en cours."))
        outcome.idle = not outcome.errors
        return outcome


def _run_guarded(
    conn: sqlite3.Connection,
    client: HttpClient,
    rules: GameRules,
    scope: Scope,
    config: Mapping[str, PowerplayAuto | BgsAuto],
    hooks: Mapping[str, str | None],
    now: datetime,
    *,
    force: Collection[str] = frozenset(),
    history: strategy.PastCycleHistory | None = None,
) -> Outcome:
    """Un passage : alertes à envoyer, rapports à publier ou réécrire, sur le périmètre Discord (`scope`). `hooks` :
    l'adresse de chaque webhook relié ; `force` : les rapports demandés pour ce passage. Les requêtes partent hors
    transaction ; chaque résultat est gardé dès qu'il est acquis, pour ne rien renvoyer au passage suivant.

    Des alertes décochées (ou sans webhook) gardent leur état tel quel : on ne sait pas, pendant ce temps, si leurs
    urgences ont cessé. Recochées, seules partent les nouvelles, les aggravations, celles d'un nouveau cycle et les
    rappels demandés ; les autres, déjà envoyées, ne repartent pas (le marquer « éteintes » à la décoche les faisait
    renvoyer six heures plus tard, 25/09/2026)."""
    outcome = Outcome()
    holds = repo.discord_alert_intents(conn)
    blocked = {(str(row["kind"]), str(row["alert_key"])) for row in holds}
    for row in holds:
        outcome.errors[str(row["channel"])] = i18n.tr(
            N_("Une alerte a peut-être été publiée. Vérifie dans Discord avant de reprendre son envoi.")
        )

    def enabled(kind: str) -> bool:
        return config[kind].alerts or (kind == "bgs" and isinstance(config[kind], BgsAuto) and config[kind].conflicts)

    alerting = [kind for kind in share.KINDS if hooks.get(kind) and enabled(kind)]
    states = {kind: load_report(conn, kind) for kind in share.KINDS}
    report_holds = {
        kind for kind, state in states.items() if state.final_attempt is not None or state.creation_attempt is not None
    }
    outcome.idle = (
        not holds
        and not report_holds
        and not any(hooks.get(kind) and (enabled(kind) or config[kind].report) for kind in share.KINDS)
    )
    # la langue de chaque salon (C3) : un seul instantané, rendu dans chacune
    languages = {kind: webhook_language(conn, kind) for kind in share.KINDS}
    due: dict[str, str] = {}
    for kind in share.KINDS:
        if states[kind].final_attempt is not None:
            creation = states[kind].public()["creation_attempt"]
            if creation and creation.get("invalid"):
                outcome.errors[kind] = i18n.tr(
                    N_("Le rapport hebdomadaire conservé est illisible ; vérifie les Réglages.")
                )
                continue
            attempt = states[kind].public()["final_attempt"] or {}
            url = hooks.get(kind)
            if (
                attempt.get("decision") == "absent"
                and url
                and config[kind].report
                and config[kind].recap
                and states[kind].last
                and share.webhook_identity(url) == attempt.get("webhook_id")
            ):
                due[kind] = "nouvelle semaine"
            else:
                outcome.errors[kind] = i18n.tr(
                    N_("Un rapport final attend ta vérification ou sa destination d'origine dans Réglages.")
                )
            continue
        if states[kind].creation_attempt is not None:
            attempt = states[kind].public()["creation_attempt"] or {}
            url = hooks.get(kind)
            same_route = bool(url and share.webhook_identity(url) == attempt.get("webhook_id"))
            decision = attempt.get("decision")
            if config[kind].report and same_route and decision == "absent" and cycle_id(now) >= attempt["cycle"]:
                due[kind] = "publication"
            elif config[kind].report and same_route and decision == "seen" and cycle_id(now) > attempt["cycle"]:
                due[kind] = "nouvelle semaine"
            elif decision != "seen" or cycle_id(now) > attempt.get("cycle", cycle_id(now)):
                outcome.errors[kind] = i18n.tr(
                    N_("Un rapport hebdomadaire attend ta vérification ou sa destination d'origine dans Réglages.")
                )
            continue
        url = hooks.get(kind)
        if url and config[kind].report:
            action = report_due(states[kind], config[kind], now, share.webhook_identity(url), languages[kind])
            if action is None and kind in force:
                action = "mise à jour"
            if action is not None:
                due[kind] = action
    if not alerting and not due:
        return outcome
    snap = snapshot(
        conn, rules, scope, config, now, alerts=frozenset(alerting), reports=frozenset(due), history=history
    )
    for kind in alerting:
        url = str(hooks[kind])
        families = {kind: snap.defense if kind == "powerplay" else snap.approach} if config[kind].alerts else {}
        if kind == "bgs" and isinstance(config[kind], BgsAuto) and config[kind].conflicts:
            families["bgs_conflict"] = snap.conflicts
        if kind == "bgs" and not scope.prefs.faction:
            families = {family: [] for family in families}
        eligible = [
            (family, alert)
            for family, current in families.items()
            for alert in pending(conn, family, current, policy(family, config[kind]), now)
        ]
        chosen = [alert for family, alert in eligible if (ALERT_KINDS[family], alert.key) not in blocked]
        family_by_id = {id(alert): family for family, alert in eligible}
        recorded = False
        confirmed_names: set[str] = set()
        unconfirmed = {id(alert) for _, alert in eligible}
        if chosen:
            try:
                lang = share.channel_lang(kind, languages[kind])
                plan = alert_batch_plan(kind, chosen, snap, now, lang=lang)
                if plan.refused:
                    outcome.errors[kind] = i18n.reason(
                        share.ShareError(
                            N_("Certaines alertes sont trop longues pour être envoyées sans perdre leur identité.")
                        )
                    )
                for batch in plan.batches:
                    attempt_id = uuid.uuid4().hex

                    def reserve(
                        batch: AlertBatch = batch,
                        family_by_id: Mapping[int, str] = family_by_id,
                        kind: str = kind,
                        attempt_id: str = attempt_id,
                        url: str = url,
                    ) -> None:
                        held = {(str(row["kind"]), str(row["alert_key"])) for row in repo.discord_alert_intents(conn)}
                        for alert in batch.alerts:
                            family = family_by_id[id(alert)]
                            if (ALERT_KINDS[family], alert.key) in held:
                                raise _AlertChanged()
                            rows = {str(row["alert_key"]): row for row in repo.share_alerts(conn, ALERT_KINDS[family])}
                            if decide(rows.get(alert.key), alert, policy(family, config[kind]), now) != alert.reason:
                                raise _AlertChanged()
                            repo.reserve_discord_alert(
                                conn,
                                attempt_id=attempt_id,
                                channel=kind,
                                webhook_id=share.webhook_identity(url),
                                kind=ALERT_KINDS[family_by_id[id(alert)]],
                                key=alert.key,
                                address=alert.address,
                                label=alert.label,
                                headline=alert.headline,
                                level=alert.level,
                                cycle=alert.cycle,
                                reason=alert.reason,
                                attempted_at=iso_utc(now),
                            )

                    try:
                        _transaction(conn, reserve)
                    except _AlertChanged:
                        continue
                    try:
                        message = share.send_manual(client, url, batch.payload)
                    except share.ManualSendUnconfirmed:
                        raise
                    except (HttpError, NetworkDisabled, NotAllowed, i18n.Refusal) as exc:
                        _transaction(conn, lambda attempt=attempt_id: repo.clear_discord_alert_intent(conn, attempt))
                        raise share.ShareError(N_("Envoi Discord annulé avant la requête.")) from exc
                    except share.ShareError:
                        _transaction(conn, lambda attempt=attempt_id: repo.clear_discord_alert_intent(conn, attempt))
                        raise
                    sent_ids = frozenset(id(alert) for alert in batch.alerts)

                    # A confirmed batch is committed before the next POST.
                    unconfirmed.difference_update(sent_ids)

                    def confirm(
                        families: Mapping[str, Sequence[Alert]] = families,
                        sent_ids: frozenset[int] = sent_ids,
                        pending: frozenset[int] = frozenset(unconfirmed),
                        attempt_id: str = attempt_id,
                    ) -> None:
                        _record_families(conn, families, sent_ids, now, pending)
                        repo.clear_discord_alert_intent(conn, attempt_id)

                    _transaction(conn, confirm)
                    outcome.message_ids.setdefault(kind, []).append(message.message_id)
                    recorded = True
                    confirmed_names.update(str(alert.data.get("name") or alert.label) for alert in batch.alerts)
                    outcome.sent[kind] = sorted(confirmed_names)
            except share.ShareError as exc:
                reason = i18n.reason(exc)
                outcome.errors[kind] = "; ".join(filter(None, (outcome.errors.get(kind), reason)))
        if not recorded and families:
            _transaction(
                conn,
                lambda f=families, pending=frozenset(unconfirmed): _record_families(conn, f, frozenset(), now, pending),
            )
    for kind, action in due.items():
        try:
            outcome.reports[kind] = _report(
                conn, client, kind, str(hooks[kind]), config[kind], snap, states[kind], now, action, languages[kind]
            )
        except share.ShareError as exc:
            reason = i18n.reason(exc)

            def record_error(k: str = kind, text: str = reason) -> None:
                current = load_report(conn, k)
                current.error = text
                save_report(conn, k, current)

            _transaction(conn, record_error)
            outcome.errors[kind] = i18n.tr(REPORT_ERROR_WORDS).format(reason)
    return outcome


def _report(
    conn: sqlite3.Connection,
    client: HttpClient,
    kind: str,
    url: str,
    config: PowerplayAuto | BgsAuto,
    snap: Snapshot,
    state: ReportState,
    now: datetime,
    action: str,
    language: str = i18n.SOURCE_LANGUAGE,
) -> str:
    """Publie ou réécrit le rapport dans la langue du salon (`language`) ; le rapport final de la semaine finie part
    dans la langue de sa dernière version (`state.language`) : l'archive d'une semaine reste dans une seule langue.
    Renvoie la clé de ce qui est arrivé (`DONE_WORDS`)."""
    payload = report_message(kind, snap, config, now, lang=share.channel_lang(kind, language))
    moment = iso_utc(now)
    webhook = share.webhook_identity(url)
    cycle = cycle_id(now)
    done = action
    creation = state.creation_attempt
    exposed_creation = _public_creation_attempt(creation)
    if (
        action == "nouvelle semaine"
        and config.recap
        and exposed_creation
        and exposed_creation.get("decision") == "seen"
    ):
        assert isinstance(creation, dict)
        final_already_recorded = state.last is None and state.final_cycle == creation["cycle"]
        if not final_already_recorded and (
            state.last != creation["payload"]
            or state.cycle != creation["cycle"]
            or state.updated_at != creation["at"]
            or state.language != creation["language"]
            or state.webhook != creation["webhook_id"]
            or state.controlled_only != creation.get("controlled_only", False)
        ):
            raise share.ShareError(N_("Le rapport hebdomadaire conservé est illisible ; vérifie les Réglages."))
    # Never repost a wider report after the player narrows the scope or carry its retry over to a new snapshot.
    wider_report = config.controlled_only and state.controlled_only is not True
    if wider_report and state.final_attempt is not None:
        retry = state.public()["final_attempt"]
        if retry.get("decision") != "absent" or retry.get("webhook_id") != webhook:
            raise share.ShareError(
                N_("Un rapport final attend ta vérification ou sa destination d'origine dans Réglages.")
            )
        expected = asdict(state)

        def retire_legacy_retry() -> None:
            current = load_report(conn, kind)
            if asdict(current) != expected:
                raise _ReportChanged()
            current.final_attempt = None
            save_report(conn, kind, current)

        try:
            _transaction(conn, retire_legacy_retry)
        except _ReportChanged:
            raise share.ShareError(N_("Le rapport a changé avant son envoi ; nouvelle tentative plus tard.")) from None
        state.final_attempt = None
    if action == "nouvelle semaine" and config.recap and state.last and not wider_report:
        week = share.channel_lang(kind, state.language)
        final_payload = share.recap(state.last, state.cycle, state.updated_at, lang=week)
        attempt = {"id": uuid.uuid4().hex, "at": moment, "cycle": state.cycle, "webhook_id": webhook}
        expected = asdict(state)
        prior = state.final_attempt
        authorized_retry = (
            isinstance(prior, Mapping) and prior.get("decision") == "absent" and prior.get("webhook_id") == webhook
        )

        def reserve_final() -> None:
            current = load_report(conn, kind)
            if asdict(current) != expected or (current.final_attempt is not None and not authorized_retry):
                raise _ReportChanged()
            current.final_attempt = attempt
            save_report(conn, kind, current)

        try:
            _transaction(conn, reserve_final)
        except _ReportChanged:
            raise share.ShareError(N_("Le rapport a changé avant son envoi ; nouvelle tentative plus tard.")) from None
        state.final_attempt = attempt
        try:
            message = share.send(client, url, final_payload)
        except share.ManualSendUnconfirmed:
            raise
        except (HttpError, NetworkDisabled, NotAllowed, i18n.Refusal, share.ShareError):

            def clear_refused() -> None:
                current = load_report(conn, kind)
                if current.final_attempt != attempt:
                    raise _ReportChanged()
                current.final_attempt = prior if authorized_retry else None
                save_report(conn, kind, current)

            _transaction(conn, clear_refused)
            state.final_attempt = prior if authorized_retry else None
            raise

        def confirm_final() -> None:
            current = load_report(conn, kind)
            if current.final_attempt != attempt:
                raise _ReportChanged()
            current.final_message_id = message.message_id
            current.final_cycle = state.cycle
            current.final_attempt = None
            current.last = None
            save_report(conn, kind, current)

        _transaction(conn, confirm_final)
        state.final_message_id = message.message_id
        state.final_cycle = state.cycle
        state.final_attempt = None
        state.last = None
        done = "final"
    message: dict[str, Any] | None = None
    if action != "publication" and state.message_id and state.webhook == webhook:
        try:
            message = share.rewrite(client, url, state.message_id, payload)
        except share.MessageGone:
            message = None
            done = "gone"
    if message is None:
        attempt = {
            "id": uuid.uuid4().hex,
            "at": moment,
            "cycle": cycle,
            "webhook_id": webhook,
            "language": language,
            "payload": payload,
        }
        attempt["controlled_only"] = config.controlled_only
        attempt["payload_digest"] = _report_creation_digest(attempt)
        if attempt["payload_digest"] is None:
            raise share.ShareError(N_("Le rapport hebdomadaire ne peut pas être conservé avant son envoi."))
        expected = asdict(state)
        prior_creation = state.creation_attempt
        prior_public = _public_creation_attempt(prior_creation) or {}
        authorized_retry = (
            prior_public.get("decision") in ("absent", "seen") and prior_public.get("webhook_id") == webhook
        )

        def reserve_creation() -> None:
            current = load_report(conn, kind)
            if asdict(current) != expected or (current.creation_attempt is not None and not authorized_retry):
                raise _ReportChanged()
            current.creation_attempt = attempt
            save_report(conn, kind, current)

        try:
            _transaction(conn, reserve_creation)
        except _ReportChanged:
            raise share.ShareError(N_("Le rapport a changé avant son envoi ; nouvelle tentative plus tard.")) from None
        state.creation_attempt = attempt
        try:
            confirmed = share.send(client, url, payload)
        except share.ManualSendUnconfirmed:
            raise
        except (HttpError, NetworkDisabled, NotAllowed, i18n.Refusal, share.ShareError):

            def clear_refused_creation() -> None:
                current = load_report(conn, kind)
                if current.creation_attempt != attempt:
                    raise _ReportChanged()
                current.creation_attempt = prior_creation if authorized_retry else None
                save_report(conn, kind, current)

            _transaction(conn, clear_refused_creation)
            state.creation_attempt = prior_creation if authorized_retry else None
            raise

        def confirm_creation() -> None:
            current = load_report(conn, kind)
            if current.creation_attempt != attempt:
                raise _ReportChanged()
            current.message_id = confirmed.message_id
            current.webhook = webhook
            current.posted_at = current.updated_at = moment
            current.cycle = cycle
            current.pinned = None
            current.error = None
            current.last = payload
            current.controlled_only = config.controlled_only
            current.language = language
            current.creation_attempt = None
            save_report(conn, kind, current)

        _transaction(conn, confirm_creation)
        return done
    state.cycle = cycle
    state.updated_at = moment
    state.pinned = bool(message.get("pinned")) if "pinned" in message else state.pinned
    state.error = None
    state.last = payload
    state.controlled_only = config.controlled_only
    state.language = language
    _transaction(conn, lambda: save_report(conn, kind, state))
    return done


def digest_payload(
    conn: sqlite3.Connection,
    rules: GameRules,
    scope: Scope,
    config: Mapping[str, PowerplayAuto | BgsAuto],
    kind: str,
    now: datetime,
    *,
    lang: Lang | None = None,
    history: strategy.PastCycleHistory | None = None,
) -> dict[str, Any]:
    """Synthèse d'un webhook partagée à la main, calculée comme les rapports, sur le même périmètre (D157, décision
    8) : sans tes cibles perso, les cibles de l'escadron marquées ★ ou dans leur section, les puissances visées des
    réglages ; dans la langue du salon, ou `lang` (la ligne de commande et `--lang`)."""
    snap = snapshot(conn, rules, scope, config, now, alerts=frozenset(), targets=kind == "powerplay", history=history)
    view = snap.pp_view if kind == "powerplay" else snap.view
    return share.digest(view, kind, now, lang=lang or channel_lang(conn, kind))


def preview(
    conn: sqlite3.Connection,
    rules: GameRules,
    scope: Scope,
    config: Mapping[str, PowerplayAuto | BgsAuto],
    kind: str,
    now: datetime,
    *,
    lang: Lang | None = None,
    history: strategy.PastCycleHistory | None = None,
) -> dict[str, Any]:
    """Ce que partirait maintenant sur un webhook, sans rien envoyer ni garder : l'alerte en attente (les alertes qui
    tiennent et ne sont pas encore parties) et le rapport de la semaine, sur le périmètre Discord (`scope`), dans la
    langue du salon (`language`), ou `lang`."""
    snap = snapshot(
        conn, rules, scope, config, now, alerts=frozenset({kind}), reports=frozenset({kind}), history=history
    )
    current = snap.defense if kind == "powerplay" else snap.approach
    waiting = pending(conn, kind, current, policy(kind, config[kind]), now) if config[kind].alerts else []
    conflicts_enabled = kind == "bgs" and isinstance(config[kind], BgsAuto) and config[kind].conflicts
    if conflicts_enabled:
        current = (current if config[kind].alerts else []) + snap.conflicts
        waiting += pending(conn, "bgs_conflict", snap.conflicts, policy("bgs_conflict", config[kind]), now)
    lang = lang or channel_lang(conn, kind)
    plan = alert_batch_plan(kind, waiting, snap, now, lang=lang) if waiting else AlertPlan((), ())
    batches = plan.batches
    result = {
        "alerts": batches[0].payload if batches else None,
        "current": len(current),
        "alerts_enabled": config[kind].alerts,
        "report": report_message(kind, snap, config[kind], now, lang=lang),
        "scope": scope.info(),  # ce que dit la phrase du périmètre, en tête de l'aperçu
        "language": lang.code,
    }
    if len(batches) > 1:
        result["alert_batches"] = [batch.payload for batch in batches]
    if plan.refused:
        result["alert_refusals"] = [alert.label for alert in plan.refused]
    if kind == "bgs" and isinstance(config[kind], BgsAuto):
        result["conflicts_enabled"] = config[kind].conflicts
    return result
