# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le cadre commun de la fenêtre, pour l'affichage, sans Qt (proposition, sections 3.1 et 4.1) : ce que disent le
bandeau de contexte (système courant, tick, mérites du cycle, recherche), la bannière d'avertissement et la santé
permanente de la barre d'état.

Rien n'est calculé ici à partir de la base : le bandeau lit `AppEngine.context()` (recalculé hors du fil de
l'interface quand un lot de journaux ou une tâche le justifie) et l'horloge ; la bannière et la santé lisent
`AppEngine.health()`, que le moteur tient en mémoire. Les seuils de fraîcheur sont ceux des tâches : une source est en
retard passé son intervalle (`Job.interval`, réglages `EMERIT_*_INTERVAL_*`) et le délai de reprise après une erreur
(`jobs.ERROR_RETRY`), ou, pour une tâche à limite (`Job.boundary`, le tick du jeudi plus une heure), collectée avant la
dernière limite passée depuis plus que ce délai ; une source jamais collectée ne l'est qu'une fois le moteur en marche
depuis plus que son seuil, et une source que ton choix retient (hors ligne, tâche désactivée, tâches automatiques
coupées) vieillit sans être en retard. Aucune règle de jeu n'est inventée pour l'affichage.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from operator import itemgetter
from typing import Any

from emerit import __version__, i18n, seed, terms
from emerit.app import present
from emerit.app.jobs import ERROR_RETRY
from emerit.app.track_view import DURATION_HOURS_MINUTES, duration
from emerit.i18n import N_, tr
from emerit.powerplay import (
    canonical_power,
    cycle_id,
    cycle_start,
    focus_name,
    parse_timestamp,
)
from emerit.strategy import TARGET_LABELS, TARGET_MARKS

# --- bandeau de contexte ----------------------------------------------------------------------------------------

WAITING = N_("En attente de ta position")
POSITION_MARK = "◉"  # devant le système où tu es : la position, pas un statut
OWN_STATE = N_("{0}, ta puissance")  # « Défendu, ta puissance »
OTHER_STATE = N_("{0} de {1}")  # « Exploité de Li Yong-Rui »
OTHER_STATE_ELIDED = N_("{0} d'{1}")  # devant une voyelle : « Consolidé d'Aisling Duval »
OWN_POWER = N_("ta puissance")
_ELIDED = "aàâeéèêëiîïoôuùûü"
SYSTEM_CLICK = N_("Clic : l'écran Ici, sur ta position.")
SYSTEM_STATE_UNKNOWN = N_("état Powerplay inconnu")
FOCUS_TODAY = N_("{0} aujourd'hui")
TICK_TEXT = N_("Tick PP dans {0}")
TICK_TIP = N_("Prochain tick Powerplay : jeudi {0} à {1} UTC, soit le {2} à {3} à ton heure ; il ouvre le cycle {4}.")
TICK_CLICK = N_("Clic : la page du tick de l'écran Stratégie (ce qui changerait jeudi au rythme actuel).")
MERITS_TEXT = N_("{0} mérites ce cycle")
MERITS_ONE = N_("1 mérite ce cycle")
MERITS_ZERO = N_("0 mérite ce cycle")
MERITS_PENDING = N_("mérites du cycle…")
MERITS_TIP = N_(
    "Tes mérites gagnés depuis le tick du jeudi {0} à {1} UTC, doublons du journal écartés : le chiffre de l'écran"
    " Bilan sur la période « depuis le tick »."
)
MERITS_PENDING_TIP = N_("Tes mérites du cycle, lus dans tes journaux : en cours de lecture.")
MERITS_CLICK = N_("Clic : l'écran Bilan.")
MERITS_OTHER_PERIOD = N_("Il garde sa période ({0}) : choisis « depuis le tick » pour y lire ce chiffre.")
SEARCH_PLACEHOLDER = N_("Chercher un système…  Ctrl+K")
SEARCH_TIP = N_(
    "Le nom d'un système connu d'Emerit, sans égard à la casse ni aux accents : la liste propose ceux qui commencent"
    " ainsi, puis ceux qui le contiennent. Entrée ouvre la ligne surlignée (la première, ou celle que tu choisis"
    " avec les flèches) dans l'écran Ici, qui cesse de suivre ta position : « Revenir à ma position » y ramène."
    " Ctrl+K met le curseur ici depuis tout écran ; Ctrl+F reste la recherche de la table des Destinations."
)
SEARCH_UNKNOWN = N_(
    "« {0} » n'est pas un système connu d'Emerit. Vérifie le nom : les systèmes arrivent avec tes sauts et les"
    " collectes."
)
SEARCH_SEVERAL = N_("Plusieurs systèmes correspondent à « {0} » : précise le nom ou choisis dans la liste.")
SEARCH_LIMIT = 12  # lignes de la liste de complétion : ce qui se lit d'un coup d'œil sous le champ


def thousands(value: float | int | None) -> str:
    """Group the rounded count in the interface language; an absent count remains zero."""
    return i18n.interface().num(value or 0)


def _owned(state: str, owner: str) -> str:
    pattern = OTHER_STATE_ELIDED if owner[:1].lower() in _ELIDED else OTHER_STATE
    return tr(pattern).format(state, owner)


def state_text(state: str | None, owner: str | None, power: str | None) -> str:
    """« Défendu, ta puissance », « Exploité de Li Yong-Rui », « Inoccupé » ; vide quand rien n'est connu. À qui est
    le système se juge comme dans l'écran Ici : son contrôleur, comparé à ta puissance."""
    word = terms.term("pp_state", state) if state else ""
    holder = canonical_power(owner)
    if holder and holder == canonical_power(power):
        return tr(OWN_STATE).format(word) if word else tr(OWN_POWER)
    if holder:
        return _owned(word, holder) if word else holder
    return word


def tick_moment(now: datetime) -> datetime:
    """Le prochain tick Powerplay (jeudi 07:00 UTC)."""
    return cycle_start(cycle_id(now) + 1)


def context_view(
    context: Mapping[str, Any] | None,
    now: datetime,
    *,
    power: str | None,
    local: tzinfo | None = None,
    recap_period: str | None = None,
) -> dict[str, Any]:
    """Les textes du bandeau de contexte à cet instant. `context` : ce que le moteur a lu (`AppEngine.context`), ou
    None tant que rien n'est lu ; le tick se lit sur l'horloge seule. `recap_period` : la période de l'écran Bilan quand
    ce n'est pas « depuis le tick » (son libellé), pour que l'infobulle des mérites dise où lire le même chiffre."""
    context = context or {}
    system = context.get("system")
    if isinstance(system, Mapping) and system.get("name"):
        name = str(system["name"])
        detail = state_text(system.get("state"), system.get("owner"), power)
        kind = system.get("target")
        marks = TARGET_MARKS.get(str(kind), "")
        focused = bool(system.get("focused"))
        lines = [" · ".join(part for part in (name, detail or tr(SYSTEM_STATE_UNKNOWN)) if part)]
        if system.get("state"):  # l'état dans l'autre client (décision 3)
            lines.extend(line for line in terms.tip("pp_state", system["state"]).splitlines() if line)
        if kind in TARGET_LABELS:
            lines.append(f"{TARGET_MARKS[kind]} {tr(TARGET_LABELS[kind])}")
        if focused:
            lines.append(tr(FOCUS_TODAY).format(focus_name(power, tr, mark=True)))
        lines.append(tr(SYSTEM_CLICK))
        shown = {"known": True, "name": name, "detail": detail, "marks": marks, "focused": focused}
    else:
        journal = context.get("journal") if isinstance(context.get("journal"), Mapping) else None
        lines = [present.here_empty(journal, first=False)["title"], tr(SYSTEM_CLICK)]
        shown = {"known": False, "name": tr(WAITING), "detail": "", "marks": "", "focused": False}
    shown["tip"] = "\n".join(lines)
    shown["text"] = " · ".join(part for part in (shown["name"], shown["detail"]) if part)
    moment = now.astimezone(UTC)
    tick = tick_moment(moment)
    hours = max((tick - moment).total_seconds() / 3600.0, 0.0)
    here = tick.astimezone(local) if local is not None else tick.astimezone()
    lang = i18n.interface()
    tick_tip = tr(TICK_TIP).format(
        lang.day_month(tick), f"{tick:%H:%M}", lang.day_month(here), f"{here:%H:%M}", cycle_id(tick)
    )
    merits = context.get("merits")
    # un chiffre lu pour un autre cycle (le tick vient de passer) ne se montre pas : le moteur le relit
    if merits is None or context.get("cycle") != cycle_id(moment):
        merits_text, merits_lines = tr(MERITS_PENDING), [tr(MERITS_PENDING_TIP)]
    else:
        count = int(merits)
        if count in (0, 1):
            merits_text = tr(MERITS_ONE if count else MERITS_ZERO)
        else:
            merits_text = tr(MERITS_TEXT).format(thousands(count))
        start = cycle_start(cycle_id(moment))
        merits_lines = [tr(MERITS_TIP).format(lang.day_month(start), f"{start:%H:%M}")]
    click = tr(MERITS_CLICK)
    if recap_period:
        click += " " + tr(MERITS_OTHER_PERIOD).format(recap_period)
    merits_lines.append(click)
    return {
        "system": shown,
        "tick": {"text": tr(TICK_TEXT).format(duration(hours)), "tip": tick_tip + "\n" + tr(TICK_CLICK)},
        "merits": {"text": merits_text, "tip": "\n".join(merits_lines)},
    }


# --- recherche globale ------------------------------------------------------------------------------------------


fold = terms.fold  # le pliage de la recherche (accents, casse, apostrophes) : celui des termes du jeu


Hit = tuple[str, int | None]  # un système trouvé : son nom et son adresse (None : un nom ajouté sans adresse)


class SystemIndex:
    """Les systèmes connus, rangés par la forme pliée de leur nom (`fold`) : la complétion du champ de recherche s'y
    fait en mémoire, à chaque frappe, sans lire la base. Construit hors du fil de l'interface.

    Chaque entrée garde son adresse : deux systèmes du même nom (des homonymes, il y en a dans la galaxie) restent
    deux lignes, que la liste distingue par leur état Powerplay (`suggestion_labels`) et qui s'ouvrent chacune par son
    adresse. Entre homonymes, le premier est celui qu'ouvre le nom tapé seul : celui dont l'état Powerplay est connu,
    puis le dernier vu, comme `repo.system_by_name`."""

    def __init__(self, entries: Iterable[Any] = ()) -> None:
        # une entrée : un nom seul, ou (nom, adresse, état Powerplay, puissance, dernière visite), la ligne de
        # `AppEngine.system_names` ; une adresse déjà vue n'est pas reprise (un site importé d'un système connu)
        shared: dict[Any, Any] = {}  # (état, puissance) : quelques couples pour 180 000 lignes, partagés
        addresses: set[int] = set()
        names: set[str] = set()  # les noms sans adresse
        rows: list[tuple[str, str, int | None, tuple[Any, Any], str]] = []
        for entry in entries:
            if isinstance(entry, str):
                name, address, state, owner, seen = entry, None, None, None, ""
            elif len(entry) == 5:
                name, address, state, owner, seen = entry
            else:
                name, address, state, owner, seen = (tuple(entry) + (None,) * 5)[:5]
            if not name:
                continue
            name = str(name)
            if address is not None:
                address = int(address)
                if address in addresses:
                    continue
                addresses.add(address)
            elif name in names:
                continue
            else:
                names.add(name)
            pair = (state, owner)
            rows.append((fold(name), name, address, shared.setdefault(pair, pair), seen or ""))
        # par nom plié puis par nom ; entre lignes du même nom, l'ordre de lecture (celui des adresses, en base)
        ordered = sorted(rows, key=itemgetter(0, 1))
        # entre homonymes (même nom plié), le préféré d'abord : état Powerplay connu, puis le dernier vu
        start = 0
        while start < len(ordered):
            end = start + 1
            while end < len(ordered) and ordered[end][0] == ordered[start][0]:
                end += 1
            if end - start > 1:
                group = ordered[start:end]
                group.sort(key=lambda row: row[4], reverse=True)  # le dernier vu d'abord (tri stable)
                group.sort(key=lambda row: 0 if row[3][0] else 1)  # puis l'état connu d'abord
                ordered[start:end] = group
            start = end
        # les noms pliés recréés dans l'ordre, côte à côte en mémoire : chaque frappe les balaie tous (« ce qui le
        # contient »), et 180 000 chaînes éparpillées entre les lignes lues en base se balaient trois fois moins vite
        self.keys = [row[0].encode().decode() for row in ordered]
        self.names = [row[1] for row in ordered]
        self.addresses: list[int | None] = [row[2] for row in ordered]
        self.details: list[tuple[Any, Any]] = [row[3] for row in ordered]
        self._seen = [row[4] for row in ordered]

    def __len__(self) -> int:
        return len(self.names)

    def add(
        self, name: str | None, address: int | None = None, state: str | None = None, owner: str | None = None
    ) -> None:
        """Ajoute un système (celui où tu viens d'arriver) sans relire la base ; déjà connu, il n'est pas doublé. Son
        adresse, quand on la connaît, en fait un homonyme possible d'un système du même nom."""
        if not name:
            return
        key = fold(name)
        index = bisect_left(self.keys, key)
        while index < len(self.keys) and self.keys[index] == key:
            if (address is not None and self.addresses[index] == address) or (
                self.names[index] == name and (address is None or self.addresses[index] is None)
            ):
                if address is not None and self.addresses[index] is None:
                    self.addresses[index] = int(address)
                return
            index += 1
        # un homonyme dont l'état est connu passe devant, comme à la lecture de la liste
        position = bisect_left(self.keys, key) if state else index
        self.keys.insert(position, key)
        self.names.insert(position, str(name))
        self.addresses.insert(position, int(address) if address is not None else None)
        self.details.insert(position, (state, owner))
        self._seen.insert(position, "")

    def _first(self, key: str) -> int | None:
        index = bisect_left(self.keys, key) if key else len(self.keys)
        return index if index < len(self.keys) and self.keys[index] == key else None

    def exact(self, text: str) -> str | None:
        """Le système dont le nom plié est exactement celui saisi, ou None (entre homonymes, le préféré)."""
        index = self._first(fold(text))
        return self.names[index] if index is not None else None

    def exact_hit(self, text: str) -> Hit | None:
        """Comme `exact`, avec l'adresse du système."""
        index = self._first(fold(text))
        return (self.names[index], self.addresses[index]) if index is not None else None

    def _positions(self, text: str, limit: int) -> list[int]:
        key = fold(text)
        if not key or limit <= 0:
            return []
        found: list[int] = []
        first = index = bisect_left(self.keys, key)
        while index < len(self.keys) and self.keys[index].startswith(key) and len(found) < limit:
            found.append(index)
            index += 1
        if len(found) < limit:
            # le reste de la liste : un balayage, borné à ce qui manque (quelques millisecondes sur 180 000 noms) ;
            # `first` à `index` : les noms déjà pris, qui commencent par la saisie
            for position, candidate in enumerate(self.keys):
                if first <= position < index:
                    continue
                if key in candidate:
                    found.append(position)
                    if len(found) >= limit:
                        break
        return found

    def matches(self, text: str, limit: int = SEARCH_LIMIT) -> list[str]:
        """Les noms à proposer pour ce qui est saisi : ceux qui commencent ainsi d'abord, puis ceux qui le
        contiennent, `limit` au plus (un nom par homonyme)."""
        return [self.names[position] for position in self._positions(text, limit)]

    def hits(self, text: str, limit: int = SEARCH_LIMIT) -> list[Hit]:
        """Comme `matches`, chaque nom avec son adresse."""
        return [(self.names[position], self.addresses[position]) for position in self._positions(text, limit)]

    def homonym_detail(self, hit: Hit) -> tuple[Any, Any] | None:
        """L'état Powerplay et la puissance d'un système qui a un homonyme dans la liste ; None s'il est seul de son
        nom."""
        name, address = hit
        key = fold(name)
        index = self._first(key)
        if index is None or index + 1 >= len(self.keys) or self.keys[index + 1] != key:
            return None
        while index < len(self.keys) and self.keys[index] == key:
            if self.addresses[index] == address and self.names[index] == name:
                return self.details[index]
            index += 1
        return None


def suggestion_labels(index: SystemIndex, hits: Sequence[Hit], power: str | None) -> list[str]:
    """Ce que la liste de complétion montre pour chaque système trouvé : son nom ; pour un homonyme, son nom et son
    état Powerplay (« Sol · Défendu de Jerome Archer », « Sol · état Powerplay inconnu »), et un rang quand cela ne
    suffit pas à les distinguer. Chaque libellé est unique : la fenêtre retrouve par lui le système choisi."""
    labels: list[str] = []
    for hit in hits:
        detail = index.homonym_detail(hit)
        label = hit[0]
        if detail is not None:
            label = f"{hit[0]} · {state_text(detail[0], detail[1], power) or tr(SYSTEM_STATE_UNKNOWN)}"
        text, rank = label, 2
        while text in labels:
            text = f"{label} ({rank})"
            rank += 1
        labels.append(text)
    return labels


def search(index: SystemIndex, text: str) -> dict[str, Any]:
    """Ce que la touche Entrée fait de ce qui est saisi : `name` et `address` (le système à ouvrir : le nom exact,
    le préféré entre homonymes, sinon le seul qui corresponde) ou `message` (plusieurs correspondent ; aucun : nom
    inconnu, dit en ligne, sans boîte modale ni renvoi à une commande). Vide : rien."""
    typed = " ".join(str(text or "").split())
    if not typed:
        return {"name": None, "address": None, "message": ""}
    exact = index.exact_hit(typed)
    if exact is not None:
        return {"name": exact[0], "address": exact[1], "message": ""}
    found = index.hits(typed, 2)
    if len(found) == 1:
        return {"name": found[0][0], "address": found[0][1], "message": ""}
    pattern = SEARCH_SEVERAL if found else SEARCH_UNKNOWN
    return {"name": None, "address": None, "message": tr(pattern).format(typed), "several": bool(found)}


# --- santé permanente et bannière -------------------------------------------------------------------------------

# Une source est en retard quand sa dernière réussite est plus vieille que son intervalle et que le délai de reprise
# après une erreur : la tâche aurait dû passer, et repasser une fois en cas d'échec.
STALE_GRACE = ERROR_RETRY
# les tâches qui apportent des données fraîches : leur âge fait passer la pastille à l'orange ; les deux premières
# sont dites dans le texte court, toutes dans l'infobulle
FRESH_SOURCES = ("markets", "powerplay", "sites", "enrich", "history")
SHORT_SOURCES = ("markets", "powerplay")
SOURCE_WORDS = {"markets": N_("marchés"), "powerplay": N_("Powerplay")}
# les noms des tâches : ceux de la table des tâches de l'écran Collecte, où mène le clic sur la santé
JOB_NAMES = present.JOB_NAMES
job_name = present.job_name
LEVELS = ("ok", "warn", "danger")  # rôles de couleur de `theme` : vert, orange, rouge
STATE_ACTIVE = N_("Collecte active")
STATE_JOURNAL_ONLY = N_("Collecte active (journaux seuls)")
STATE_EDDN_ONLY = N_("Collecte active (EDDN seul)")
STATE_OFFLINE = N_("Hors ligne (journaux seuls)")
STATE_OFF = N_("Collecte coupée")
STATE_OTHER = N_("Un autre Emerit collecte")
STATE_MISSING = N_("Journaux introuvables")
STATE_BACK = N_("Relance nécessaire")
STATE_WRITE = N_("Écriture impossible")
STATE_JOB = N_("Calcul en erreur")
STATE_WARNING = N_("Avertissement du moteur")
SOURCE_AGE = N_("{0} {1}")  # « marchés il y a 2 h »
SOURCE_LATE = N_("{0} {1}, en retard")
SOURCE_HELD = N_("{0} {1}, en pause")  # passé son seuil, mais la collecte ne peut pas passer par ton choix
SOURCE_NEVER = N_("{0} : aucune collecte")
SOURCE_PENDING = N_("{0} : à venir")  # jamais collectée, le moteur vient de démarrer : rien n'est en retard
SOURCE_ERROR = N_("{0} : dernier essai en erreur")
REASONS_JOIN = N_(" ; ")  # entre les causes de l'orange ou du rouge (« marchés … ; Powerplay … »)
TIP_JOB_LINE = N_("• {0} : {1}")  # « • marchés (Ardent) : il y a 2 h · prochaine collecte dans 4 h »
TIP_HELD = N_("Collecte en pause par ton choix : {0}.")
TIP_RUNNING = N_("En cours : {0}")
TIP_COLLECT = {
    (True, True): N_("Collecte : journaux du jeu et EDDN"),
    (True, False): N_("Collecte : journaux du jeu seuls (EDDN coupé)"),
    (False, True): N_("Collecte : EDDN seul (les journaux du jeu ne sont pas lus)"),
    (False, False): N_("Collecte : cette fenêtre n'écoute ni les journaux ni EDDN"),
}
TIP_JOURNAL = N_("Journaux : {0} lignes lues, {1} événements retenus")
TIP_JOURNAL_LAST = N_("dernier événement {0}")
TIP_INITIAL_IMPORT = N_("Import de l’historique des journaux en cours.")
TIP_EDDN = N_("EDDN : {0} messages reçus, {1} gardés, {2} reconnexions")
TIP_WRITER = N_("Base : {0} écritures appliquées, {1} rejetées, {2} en attente")
TIP_WRITE_FAILURE = N_(
    "Un problème est survenu lors de l'enregistrement. Le journal technique de l'écran Collecte donne le détail."
)
TIP_RETENTION = N_(
    "Relecture des journaux nécessaire (nouveaux événements retenus) : lancée seule si cette fenêtre collecte"
)
TIP_SOURCES = N_("Dernière réussite et prochain passage de chaque tâche :")
TIP_LATE = N_("en retard (seuil : {0})")
TIP_LATE_TICK = N_("en retard (collectée avant le tick du jeudi)")
TIP_NEVER = N_("pas encore")
TIP_ERROR = N_("dernier essai en erreur")
TIP_AND_TICK = N_("et {0} après le tick du jeudi")
# quand une tâche repassera : une collecte pour les tâches réseau, un passage pour les calculs locaux
NEXT_RUNNING = N_("en cours")
NEXT_DISABLED = N_("désactivée")
NEXT_OFFLINE = N_("aucune collecte : mode hors ligne")
NEXT_JOBS_OFF = N_("aucun passage : tâches automatiques coupées")
NEXT_ON_DEMAND = N_("à la demande")
NEXT_COLLECT_NOW = N_("prochaine collecte imminente")
NEXT_COLLECT_IN = N_("prochaine collecte dans {0}")
NEXT_RUN_NOW = N_("prochain passage imminent")
NEXT_RUN_IN = N_("prochain passage dans {0}")
TIP_OFFLINE = N_("Mode hors ligne : aucune tâche réseau ne passe.")
TIP_JOBS_OFF = N_("Tâches automatiques coupées (EMERIT_JOBS_ENABLED) : rien ne se rafraîchit seul.")
TIP_NO_BUTTON = N_(
    "Aucun bouton ne demande une collecte : chaque tâche passe seule, à son heure, derrière son plancher."
)
TIP_CLICK = N_("Clic : l'écran Collecte.")
LEVEL_WORDS = {
    "ok": N_("Tout arrive à l'heure."),
    "warn": N_("Attention : {0}."),
    "danger": N_("Erreur : {0}."),
}
BANNER_JOURNAL_MISSING = N_("Dossier des journaux introuvable ({0}) : Emerit ne lit ni ta position ni tes gains.")
BANNER_JOURNAL_CHOSEN = N_(
    "Dossier des journaux introuvable ({0}). Le dossier que tu as choisi, {1}, sera lu au prochain lancement d'Emerit."
)
BANNER_JOURNAL_BACK = N_("Le dossier des journaux ({0}) manquait au lancement : relance Emerit pour qu'il soit lu.")
BANNER_JOURNAL_ACTION = N_("Choisir le dossier…")
JOURNAL_SETTINGS_ACTION = N_("Réglages des journaux")
BANNER_OTHER = N_(
    "Un autre Emerit collecte déjà (processus {0}) : cette fenêtre n'écoute ni les journaux ni EDDN. Elle lit ce"
    " qu'il écrit dans la base ; ferme-le puis relance Emerit pour collecter ici."
)
BANNER_WRITER = N_(
    "Emerit n'écrit plus dans sa base : ce que lisent les journaux et EDDN est perdu jusqu'au prochain lancement."
    " Le journal technique de l'écran Collecte dit pourquoi."
)
BANNER_JOB = N_("Calcul en erreur, « {0} » : {1}.")
BANNER_DERIVATION_PENDING = N_(
    "Mise à jour des sessions, ventes et visites non confirmée ; les données affichées peuvent être incomplètes."
)
BANNER_DERIVATION_JOB = N_("La mise à jour des données n'a pas pu se terminer")
BANNER_RANKING_CAPACITY = N_("Le classement contient trop de détails pour être chargé.")
BANNER_COLLECT_ACTION = N_("Voir la collecte")
BANNER_WARNING = N_("Avertissement du moteur : {0}")
BANNER_UPDATE = N_("Emerit {0} est disponible (tu as la {1}).")
BANNER_UPDATE_ACTION = N_("Voir la mise à jour")
# ce que fait le bouton d'une bannière : la fenêtre y associe son geste
ACTION_JOURNAL, ACTION_COLLECT, ACTION_UPDATE = "journal", "collect", "update"


def journal_details_view(health: Mapping[str, Any] | None, *, language: i18n.Lang | None = None) -> dict[str, str]:
    """Project acquired journal facts; a historical date never establishes the reading mode."""
    language = language or i18n.interface()
    data = health if isinstance(health, Mapping) else {}
    journal = data.get("journal")
    status = language.tr("État de lecture inconnu")
    if isinstance(journal, Mapping) and type(journal.get("reading")) is bool and "why" in journal:
        reading, why = journal["reading"], journal["why"]
        if reading and why is None:
            status = language.tr("Lecture activée pour cette session")
        elif not reading and type(why) is str and why == "off":
            status = language.tr("Lecture désactivée pour cette session")
        elif not reading and type(why) is str and why == "missing":
            status = language.tr("Dossier des journaux introuvable")
        elif not reading and type(why) is str and why == "other":
            status = language.tr("Un autre Emerit collecte déjà : cette fenêtre ne lit pas les journaux")

    known = language.tr("Dernier événement de journal connu : date inconnue")
    stamp = data.get("last_journal_at")
    if type(stamp) is str and stamp:
        try:
            moment = parse_timestamp(stamp).astimezone(UTC)
        except (ValueError, TypeError, OverflowError):
            pass
        else:
            date = language.date(moment) + f" {moment:%H:%M} UTC"
            known = language.tr("Dernier événement de journal connu : {0}").format(date)
    return {
        "status_text": status,
        "known_event_text": known,
        "known_event_note": language.tr(
            "Cette date peut venir de cette session ou de l'historique. Elle n'indique pas une lecture récente du"
            " dossier affiché."
        ),
    }


def _collection_count(value: Any, language: i18n.Lang) -> str:
    """Format only received nonnegative integral counts, never an absent zero."""
    return language.num(value) if type(value) is int and value >= 0 else language.tr("inconnu")


def _collection_moment(value: Any, now: datetime) -> datetime | None:
    """Accept an explicit aware observation no later than the supplied clock."""
    if type(value) is not str or not value or now.tzinfo is None or now.utcoffset() is None:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None or result > now:
            return None
        return result.astimezone(UTC)
    except (ValueError, OverflowError, TypeError):
        return None


def _collection_job_counts(data: Mapping[str, Any], now: datetime) -> tuple[int | None, ...]:
    """Reuse canonical task states only after their required facts are received."""
    jobs = data.get("jobs")
    if not isinstance(jobs, (list, tuple)) or any(not isinstance(job, Mapping) for job in jobs):
        return (None,) * 4
    names = [job.get("name") for job in jobs]
    if any(type(name) is not str or not name for name in names) or len(set(names)) != len(names):
        return (None,) * 4
    running = sum(job["running"] for job in jobs) if all(type(job.get("running")) is bool for job in jobs) else None
    failed = (
        sum(job["last_status"] == "erreur" for job in jobs)
        if all("last_status" in job and job["last_status"] in (None, "ok", "erreur", "roles_pending") for job in jobs)
        else None
    )
    held_valid = all(type(data.get(key)) is bool for key in ("jobs_enabled", "offline")) and all(
        type(job.get(key)) is bool for job in jobs for key in ("running", "enabled", "network")
    )
    paused = sum(held(job, data) is not None for job in jobs) if held_valid or not jobs else None
    date_keys = ("last_ok_at", "boundary_at")
    dates_valid = "started_at" in data and (
        data["started_at"] is None or _collection_moment(data["started_at"], now) is not None
    )
    stale_valid = (
        held_valid
        and dates_valid
        and all(
            "interval_seconds" in job
            and (
                job["interval_seconds"] is None
                or (
                    type(job["interval_seconds"]) in (int, float)
                    and math.isfinite(job["interval_seconds"])
                    and job["interval_seconds"] >= 0
                )
            )
            and all(
                key in job and (job[key] is None or _collection_moment(job[key], now) is not None) for key in date_keys
            )
            for job in jobs
        )
    )
    stale = sum(source_state(job, now, data)["stale"] for job in jobs) if stale_valid or not jobs else None
    return running, failed, stale, paused


def collection_health_view(
    health: Mapping[str, Any] | None,
    now: datetime,
    *,
    database: Mapping[str, Any] | None = None,
    language: i18n.Lang | None = None,
) -> dict[str, Any]:
    """Present four collection cards from detached received facts, with no acquisition."""
    language = language or i18n.interface()
    data = health if isinstance(health, Mapping) else {}
    counters = data.get("counters")
    counters = counters if isinstance(counters, Mapping) else {}

    def counts(key: str, fields: tuple[str, ...], pattern: str) -> str:
        values = counters.get(key)
        values = values if isinstance(values, Mapping) else {}
        return language.tr(pattern).format(*(_collection_count(values.get(field), language) for field in fields))

    collecting, other = data.get("collecting"), data.get("other_collector")
    overview = language.tr("État de la collecte inconnu")
    if collecting is True:
        overview = language.tr("Cette fenêtre collecte")
    elif collecting is False:
        overview = (
            language.tr(STATE_OTHER) if isinstance(other, Mapping) else language.tr("Cette fenêtre ne collecte pas")
        )
    journal = journal_details_view(data, language=language)
    journal_lines = [
        journal["known_event_text"],
        journal["known_event_note"],
        language.tr("Cette session d’Emerit"),
        counts("journal", ("lines", "events"), N_("Journaux : {0} lignes lues, {1} événements retenus")),
    ]
    if data.get("initial_import_active") is True:
        journal_lines.append(language.tr(TIP_INITIAL_IMPORT))
    elif data.get("retention_ok") is False:
        journal_lines.append(language.tr("Relecture des journaux nécessaire : utilise « Relire les journaux »."))
    elif data.get("retention_ok") is not True:
        journal_lines.append(language.tr("État de la relecture des journaux inconnu"))
    journal_fact = data.get("journal")
    journal_action = None
    if (
        data.get("journal_missing") is True
        and isinstance(journal_fact, Mapping)
        and journal_fact.get("reading") is False
        and journal_fact.get("why") == "missing"
    ):
        journal_action = {"key": ACTION_JOURNAL, "label": language.tr(JOURNAL_SETTINGS_ACTION)}
    enabled, offline = data.get("eddn_enabled"), data.get("offline")
    eddn_status = language.tr("État de réception EDDN inconnu")
    if enabled is False:
        if isinstance(other, Mapping):
            eddn_status = language.tr("Un autre Emerit collecte déjà : cette fenêtre ne reçoit pas EDDN")
        elif offline is True:
            eddn_status = language.tr("Mode hors ligne : réception EDDN désactivée")
        else:
            eddn_status = language.tr("Réception EDDN désactivée")
    elif enabled is True and offline is False and "other_collector" in data and other is None:
        eddn_status = language.tr("Réception EDDN activée")
    failure, stopped = data.get("write_failure"), data.get("writer_stopped")
    write_status = language.tr("État des écritures inconnu")
    failed = isinstance(failure, Mapping) and all(
        type(failure.get(key)) is str and bool(failure[key]) for key in ("label", "error")
    )
    if failed or stopped is True:
        write_status = language.tr(STATE_WRITE)
    elif "write_failure" in data and failure is None and stopped is False:
        write_status = language.tr("Aucune erreur d’écriture signalée")
    database_lines = [
        language.tr("Cette session d’Emerit"),
        counts(
            "writer",
            ("applied", "failures", "backlog"),
            N_("Base : {0} écritures appliquées, {1} rejetées, {2} en attente"),
        ),
        language.tr("Totaux de la base"),
    ]
    db = database if isinstance(database, Mapping) else {}
    status = db.get("status")
    status = status if isinstance(status, Mapping) else {}
    for key, text in (
        ("journal_events", N_("Événements de journal : {0}")),
        ("systems_with_powerplay", N_("Systèmes avec état Powerplay : {0}")),
        ("mined_sales_with_merits", N_("Ventes de minerai avec mérites : {0}")),
    ):
        database_lines.append(language.tr(text).format(_collection_count(status.get(key), language)))
    stamp = _collection_moment(db.get("at"), now)
    database_lines.append(
        language.tr("Résumé daté du {0}").format(language.date(stamp) + f" {stamp:%H:%M} UTC")
        if stamp is not None
        else language.tr("Date du résumé inconnue")
    )
    database_lines.append(
        language.tr("Cette date est celle du résumé reçu, pas celle d’une nouvelle lecture de la base.")
    )
    if db.get("previous") is True and isinstance(db.get("status"), Mapping):
        database_lines.append(
            language.tr("La nouvelle lecture du résumé a échoué. Le dernier résumé reçu reste affiché.")
        )
    elif db.get("failed") is True:
        database_lines.append(language.tr("Le résumé de la base n’a pas pu être lu."))
    if failed or stopped is True:
        database_lines.append(language.tr(TIP_WRITE_FAILURE))
    jobs_enabled = data.get("jobs_enabled")
    jobs_status = language.tr("État des tâches automatiques inconnu")
    if jobs_enabled is True:
        jobs_status = language.tr("Tâches automatiques activées")
    elif jobs_enabled is False:
        jobs_status = language.tr("Tâches automatiques coupées")
    job_lines = [
        language.tr(text).format(_collection_count(value, language))
        for text, value in zip(
            (
                N_("Tâches en cours : {0}"),
                N_("Tâches dont le dernier essai a échoué : {0}"),
                N_("Tâches en retard : {0}"),
                N_("Tâches en pause : {0}"),
            ),
            _collection_job_counts(data, now),
            strict=True,
        )
    ]
    warnings = data.get("warnings")
    warnings = [item for item in warnings if type(item) is str] if isinstance(warnings, (list, tuple)) else []
    if type(db.get("uncertain_discord_alerts")) is int and db["uncertain_discord_alerts"] > 0:
        warnings.append(
            language.tr("Une alerte Discord est à vérifier : ouvre l'écran Réglages pour choisir la suite.")
        )
    return {
        "overview": overview,
        "warnings": warnings,
        "cards": [
            {
                "key": "journals",
                "title": language.tr("Journaux du jeu"),
                "status": journal["status_text"],
                "lines": journal_lines,
                "action": journal_action,
            },
            {
                "key": "players",
                "title": language.tr("Données des joueurs"),
                "status": eddn_status,
                "lines": [
                    language.tr("Cette session d’Emerit"),
                    counts(
                        "eddn",
                        ("received", "kept", "reconnects"),
                        N_("EDDN : {0} messages reçus, {1} gardés, {2} reconnexions"),
                    ),
                ],
                "action": None,
            },
            {
                "key": "database",
                "title": language.tr("Base locale"),
                "status": write_status,
                "lines": database_lines,
                "action": None,
            },
            {
                "key": "jobs",
                "title": language.tr("Collectes programmées"),
                "status": jobs_status,
                "lines": job_lines,
                "action": None,
            },
        ],
    }


def starter_data_view(health: Mapping[str, Any] | None) -> dict[str, str]:
    """Describe local marker presence without inferring installation time or current provenance."""
    data = health if isinstance(health, Mapping) else {}
    record = data.get("starter_data")
    markers = record.get("markers") if isinstance(record, Mapping) else None
    keys = (seed.INSTALLED_META_KEY, seed.DECLINED_META_KEY)
    if (
        not isinstance(record, Mapping)
        or type(record.get("path")) is not str
        or not record["path"]
        or not isinstance(markers, Mapping)
        or any(
            type(key) is not str or key not in keys or type(value) not in (str, bytes, int, float, type(None))
            for key, value in markers.items()
        )
    ):
        markers = None
    status = tr("Informations locales indisponibles")
    dates = []
    if markers is not None:
        installed, declined = (key in markers for key in keys)
        if installed and declined:
            status = tr("Traces d'installation et de refus enregistrées")
        elif installed:
            status = tr("Trace d'installation enregistrée")
        elif declined:
            status = tr("Refus enregistré")
        else:
            status = tr("Aucune trace locale enregistrée")
        for key in keys:
            if key not in markers:
                continue
            value = markers[key]
            date = None
            if type(value) is str and value and len(value) <= 64:
                try:
                    moment = parse_timestamp(value).astimezone(UTC)
                except (ValueError, TypeError, OverflowError):
                    pass
                else:
                    date = i18n.interface().date(moment) + f" {moment:%H:%M} UTC"
            if key == seed.INSTALLED_META_KEY:
                dates.append(
                    tr("Date de construction déclarée : {0}").format(date)
                    if date is not None
                    else tr("Date de construction inconnue")
                )
            else:
                dates.append(
                    tr("Refus enregistré le {0}").format(date)
                    if date is not None
                    else tr("Refus enregistré, date inconnue")
                )
    if data.get("offline") is True:
        cause = tr("Aucune proposition au lancement en mode hors ligne.")
    elif data.get("starter_data_configured") is False:
        cause = tr("Aucune proposition au lancement : aucune adresse configurée.")
    elif markers:
        cause = tr("Une trace locale empêche la proposition automatique au lancement.")
    else:
        cause = tr("Proposition au lancement non évaluée ici.")
    return {
        "status_text": status,
        "dates_text": "\n".join(dates),
        "cause_text": cause,
        "definition_text": tr(
            "Les données de départ fournissent des données publiques sur les systèmes, stations et marchés pour"
            " commencer."
        ),
        "limits_text": tr(
            "L'origine exacte, la date d'installation et le périmètre ne sont pas enregistrés. L'absence de trace"
            " ne signifie pas qu'aucune installation n'a eu lieu."
        ),
    }


def span(hours: float) -> str:
    """Une durée à la minute près tant qu'elle compte des heures et des minutes (« 6 h 30 », un seuil de fraîcheur) ;
    sinon comme `track_view.duration`."""
    minutes = round(max(float(hours), 0.0) * 60)
    whole, rest = divmod(minutes, 60)
    if 0 < whole < 48 and rest:
        return tr(DURATION_HOURS_MINUTES).format(whole, f"{rest:02d}")
    return duration(hours)


def _after_colon(text: str) -> str:
    """Un état court repris après « Erreur : » ou « Attention : » dans l'infobulle : sans majuscule initiale, comme le
    veut la typographie après un deux-points (« Erreur : écriture impossible ») ; un sigle garde la sienne."""
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def _hours_since(now: datetime, stamp: Any) -> float | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return max((now - parse_timestamp(stamp)).total_seconds() / 3600.0, 0.0)
    except ValueError:
        return None


def held(job: Mapping[str, Any], health: Mapping[str, Any] | None) -> str | None:
    """Pourquoi une tâche ne peut pas passer par ton choix : « disabled » (désactivée), « jobs_off » (tâches
    automatiques coupées, EMERIT_JOBS_ENABLED), « offline » (une tâche réseau en mode hors ligne) ; None quand rien ne
    la retient. Une source retenue vieillit sans être en retard : ce n'est pas une panne."""
    health = health or {}
    if job.get("running"):
        return None
    if not job.get("enabled", True):
        return "disabled"
    if not health.get("jobs_enabled", True):
        return "jobs_off"
    if job.get("network") and health.get("offline"):
        return "offline"
    return None


def source_state(job: Mapping[str, Any], now: datetime, health: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """L'âge de ce qu'une tâche a apporté et son seuil de fraîcheur : `age_hours` (None : jamais réussie),
    `threshold_hours` (son intervalle, plus le délai de reprise après une erreur ; None sans intervalle), `late`
    (seuil dépassé ; une tâche à limite, collectée avant la dernière limite passée depuis plus que le délai de reprise :
    les états d'avant le tick ; jamais réussie alors que le moteur tourne depuis plus que le seuil), `before_tick` (en
    retard à cause de la limite), `held` (pourquoi la tâche ne peut pas passer par ton choix, `held`), `stale` (en
    retard et pas retenue : ce qui fait l'orange), `error` (dernier passage en erreur)."""
    health = health or {}
    age = _hours_since(now, job.get("last_ok_at"))
    interval = job.get("interval_seconds")
    grace = STALE_GRACE.total_seconds() / 3600.0
    threshold = float(interval) / 3600.0 + grace if interval else None
    late = before_tick = False
    if threshold is not None:
        if age is None:
            # jamais réussie : au premier lancement (ou après la base de départ, qui ne date aucune tâche), la
            # première collecte arrive dans la minute ; en retard seulement si elle n'est pas venue dans le seuil
            running = _hours_since(now, health.get("started_at"))
            late = running is not None and running > threshold
        else:
            late = age > threshold
    # la limite de la tâche (le tick du jeudi plus une heure) : ce qui a été collecté avant elle est d'avant le tick
    edge = _hours_since(now, job.get("boundary_at"))
    if age is not None and edge is not None and age > edge and edge > grace and not late:
        late = before_tick = True
    reason = held(job, health)
    return {
        "name": str(job.get("name") or ""),
        "age_hours": age,
        "threshold_hours": threshold,
        "late": late,
        "before_tick": before_tick,
        "held": reason,
        "stale": late and reason is None,
        "error": job.get("last_status") == "erreur",
    }


def _next_text(job: Mapping[str, Any], health: Mapping[str, Any]) -> str:
    """Quand la tâche repassera : « prochaine collecte dans 4 h », « prochain passage imminent », « en cours », ou
    pourquoi elle ne passera pas (désactivée, hors ligne, tâches coupées, à la demande)."""
    if job.get("running"):
        return tr(NEXT_RUNNING)
    reason = held(job, health)
    if reason is not None:
        return tr({"disabled": NEXT_DISABLED, "jobs_off": NEXT_JOBS_OFF, "offline": NEXT_OFFLINE}[reason])
    network = bool(job.get("network"))
    due = job.get("due_in_seconds")
    if due is None:
        return tr(NEXT_ON_DEMAND)
    if due <= 0:
        return tr(NEXT_COLLECT_NOW if network else NEXT_RUN_NOW)
    return tr(NEXT_COLLECT_IN if network else NEXT_RUN_IN).format(present.job_wait(due))


def _job_line(job: Mapping[str, Any], health: Mapping[str, Any], now: datetime) -> str:
    state = source_state(job, now, health)
    parts: list[str] = []
    if state["age_hours"] is None:
        parts.append(tr(TIP_NEVER))
    else:
        parts.append(present.ago_text(state["age_hours"]))
    if state["error"]:
        summary = present.job_summary(job).strip()
        parts.append(tr(TIP_ERROR) + (f" ({summary})" if summary else ""))
    if state["stale"] and state["name"] in FRESH_SOURCES:
        if state["before_tick"]:
            parts.append(tr(TIP_LATE_TICK))
        else:
            parts.append(tr(TIP_LATE).format(span(state["threshold_hours"])))
    upcoming = _next_text(job, health)
    passes = not job.get("running") and held(job, health) is None and job.get("due_in_seconds") is not None
    if job.get("boundary") and health.get("tick_settle_hours") and passes:
        upcoming += " " + tr(TIP_AND_TICK).format(duration(float(health["tick_settle_hours"])))
    parts.append(upcoming)
    return tr(TIP_JOB_LINE).format(job_name(job), " · ".join(parts))


def _listed(job: Mapping[str, Any]) -> bool:
    """Les tâches que l'infobulle liste : celles qui reviennent à intervalle, et les autres quand elles sont demandées,
    en cours ou en erreur."""
    return bool(
        job.get("interval_seconds") or job.get("running") or job.get("requested") or job.get("last_status") == "erreur"
    )


def banners(
    health: Mapping[str, Any] | None, *, job_targets: bool = False, journal_choice_allowed: bool = True
) -> list[dict[str, Any]]:
    """Les avertissements à tenir sous les yeux jusqu'à leur résolution, du plus grave au moins grave : `key`
    (stable), `tone` (« danger », « warn », « info »), `text`, et le bouton (`action`, `action_label`) quand un geste y
    remédie. Aucun ne se ferme à la main : il disparaît quand sa cause disparaît."""
    health = health or {}
    found: list[dict[str, Any]] = []

    def add(key: str, tone: str, text: str, action: str | None = None, label: str | None = None) -> None:
        # jamais `tr("")` : gettext y rend l'en-tête du catalogue (« Content-Type: … » dans l'interface anglaise)
        found.append(
            {"key": key, "tone": tone, "text": text, "action": action, "action_label": tr(label) if label else ""}
        )

    journal = health.get("journal") if isinstance(health.get("journal"), Mapping) else {}
    other = health.get("other_collector")
    path = str(journal.get("path") or "?")
    covered = 0  # avertissements du moteur que ces bannières disent déjà, en clair
    if isinstance(other, Mapping):
        add("other_collector", "danger", tr(BANNER_OTHER).format(other.get("pid") or "?"))
        covered += 1
    # le moteur l'a constaté au lancement (`journal_missing`, son avertissement) : un dossier absent alors que la
    # lecture des journaux est coupée exprès (--no-journal) n'est pas une erreur, la santé dit « Collecte coupée »
    if health.get("journal_missing") and not journal.get("reading") and journal.get("why") == "missing":
        chosen = health.get("journal_choice") if journal_choice_allowed else None
        text = tr(BANNER_JOURNAL_CHOSEN).format(path, chosen) if chosen else tr(BANNER_JOURNAL_MISSING).format(path)
        action = BANNER_JOURNAL_ACTION if journal_choice_allowed else JOURNAL_SETTINGS_ACTION
        add("journal_missing", "danger", text, ACTION_JOURNAL, action)
        covered += 1
    elif health.get("journal_missing") and not journal.get("reading"):
        add("journal_back", "warn", tr(BANNER_JOURNAL_BACK).format(path))
        covered += 1
    if health.get("writer_stopped"):
        add("writer", "danger", tr(BANNER_WRITER), ACTION_COLLECT, BANNER_COLLECT_ACTION)
    derivation_pending = health.get("derivation_pending") is True and health.get("started") is True
    if derivation_pending:
        add("derivation_pending", "warn", tr(BANNER_DERIVATION_PENDING), ACTION_COLLECT, BANNER_COLLECT_ACTION)
    for job in health.get("jobs") or []:
        if job.get("network") or job.get("last_status") != "erreur":
            continue  # une source en erreur fait l'orange de la santé ; ici, les calculs et les écritures locales
        summary = str(job.get("last_summary") or "?")
        collision = summary.startswith("DerivationSnapshotChanged:")
        if collision and derivation_pending:
            continue
        retry = present.job_retry_text(job, health.get("jobs_enabled", True))
        visible_summary = (
            present.job_summary(job)
            if job.get("name") == "candidates"
            and type(job.get("last_outcome")) is str
            and job.get("last_outcome") in present.RANKING_JOB_OUTCOMES
            else tr(BANNER_DERIVATION_JOB)
            if collision
            or (
                job.get("name") == "candidates"
                and (job.get("inputs_blocked") or summary.startswith("RankingSpoolError:"))
            )
            else summary.rstrip(". ")
        )
        text = tr(BANNER_JOB).format(job_name(job), visible_summary) + " " + retry
        add(f"job:{job.get('name')}", "danger", text, ACTION_COLLECT, BANNER_COLLECT_ACTION)
        if job_targets and type(job.get("name")) is str and job["name"].strip():
            found[-1]["job_name"] = job["name"]
    warnings = [str(item) for item in health.get("warnings") or []]
    for index, warning in enumerate(warnings[covered:] if covered <= len(warnings) else []):
        add(f"warning:{index}", "danger", tr(BANNER_WARNING).format(warning))
    update = health.get("update")
    if isinstance(update, Mapping) and update.get("version"):
        text = tr(BANNER_UPDATE).format(update["version"], __version__)
        add("update", "info", text, ACTION_UPDATE, BANNER_UPDATE_ACTION)
    order = {"danger": 0, "warn": 1, "info": 2}
    return sorted(found, key=lambda banner: order[banner["tone"]])


def health_view(health: Mapping[str, Any] | None, now: datetime) -> dict[str, Any]:
    """La santé de la collecte pour la barre d'état : `level` (« ok », « warn », « danger »), `text` (court :
    « Collecte active · marchés il y a 2 h · Powerplay il y a 5 h »), `tip` (compteurs des journaux et d'EDDN, âge de
    chaque source, prochaine collecte de chaque tâche), `running` (les tâches en cours).

    Rouge : un avertissement du moteur ou une erreur durable, ceux de la bannière ; orange : une source passé son
    seuil de fraîcheur (`source_state`), une source en erreur, ou une fenêtre qui ne collecte pas ; vert sinon. La
    couleur n'est jamais seule : le texte dit la cause."""
    health = health or {}
    jobs = [job for job in health.get("jobs") or [] if isinstance(job, Mapping)]
    by_name = {str(job.get("name")): job for job in jobs}
    alerts = [banner for banner in banners(health) if banner["tone"] != "info"]
    write_failed = isinstance(health.get("write_failure"), Mapping)
    journal_on, eddn_on = bool(health.get("journal_enabled")), bool(health.get("eddn_enabled"))
    reasons: list[str] = []
    level = "ok"
    if alerts:
        level = "danger" if any(banner["tone"] == "danger" for banner in alerts) else "warn"
        key = str(alerts[0]["key"])
        if key == "other_collector":
            state = tr(STATE_OTHER)
        elif key == "journal_missing":
            state = tr(STATE_MISSING)
        elif key == "journal_back":
            state = tr(STATE_BACK)  # le dossier est revenu : la bannière dit de relancer, la santé aussi
        elif key == "writer":
            state = tr(STATE_WRITE)
        elif key.startswith("job:"):
            state = tr(STATE_JOB)
        else:
            state = tr(STATE_WARNING)
        reasons.append(_after_colon(state))
    elif journal_on and eddn_on:
        state = tr(STATE_ACTIVE)
    elif journal_on and health.get("offline"):
        state = tr(STATE_OFFLINE)  # EDDN et les tâches réseau coupés par ton choix
    elif journal_on:
        state = tr(STATE_JOURNAL_ONLY)
    elif eddn_on:
        state = tr(STATE_EDDN_ONLY)
    else:
        state = tr(STATE_OFF)
    if write_failed:
        # The reserved health indicator owns this persistent failure; no extra banner or raw exception.
        level, state = "danger", tr(STATE_WRITE)
        reason = _after_colon(state)
        if reason not in reasons:
            reasons.insert(0, reason)
    if level == "ok" and not journal_on:
        level = "warn"  # sans les journaux, ni ta position ni tes gains n'arrivent : ce n'est pas un état sain
        reasons.append(_after_colon(state))
    short = [state]
    sources: list[dict[str, Any]] = []
    paused: list[str] = []
    for name in FRESH_SOURCES:
        job = by_name.get(name)
        if job is None:
            continue
        source = source_state(job, now, health)
        sources.append(source)
        word = tr(SOURCE_WORDS[name]) if name in SOURCE_WORDS else job_name(job)
        paused_here = source["late"] and source["held"] is not None
        if source["age_hours"] is None:
            # jamais collectée : « à venir » tant que la première collecte n'est ni en retard, ni en erreur, ni empêchée
            coming = not (source["late"] or source["error"] or source["held"])
            text = tr(SOURCE_PENDING if coming else SOURCE_NEVER).format(word)
        else:
            if source["stale"]:
                pattern = SOURCE_LATE
            elif paused_here:
                pattern = SOURCE_HELD
            else:
                pattern = SOURCE_AGE
            text = tr(pattern).format(word, present.ago_text(source["age_hours"]))
        if name in SHORT_SOURCES:
            short.append(text)
        if paused_here:
            paused.append(word)
        if source["stale"] or source["error"]:
            if level == "ok":
                level = "warn"
            reasons.append(text if not source["error"] or source["stale"] else tr(SOURCE_ERROR).format(word))
    running = [job_name(job) for job in jobs if job.get("running")]
    lines: list[str] = []
    if level == "ok":
        lines.append(tr(TIP_HELD).format(", ".join(paused)) if paused else tr(LEVEL_WORDS["ok"]))
    else:
        lines.append(tr(LEVEL_WORDS[level]).format(tr(REASONS_JOIN).join(reasons)))
    if write_failed:
        lines.append(tr(TIP_WRITE_FAILURE))
    if running:
        lines.append(tr(TIP_RUNNING).format(", ".join(running)))
    lines.append(tr(TIP_COLLECT[(journal_on, eddn_on)]))
    counters = health.get("counters") if isinstance(health.get("counters"), Mapping) else {}
    journal = counters.get("journal")
    last = _hours_since(now, health.get("last_journal_at"))
    if isinstance(journal, Mapping):
        line = tr(TIP_JOURNAL).format(thousands(journal.get("lines")), thousands(journal.get("events")))
        if last is not None:
            line += " · " + tr(TIP_JOURNAL_LAST).format(present.ago_text(last))
        lines.append(line)
    eddn = counters.get("eddn")
    if isinstance(eddn, Mapping):
        lines.append(
            tr(TIP_EDDN).format(
                thousands(eddn.get("received")), thousands(eddn.get("kept")), thousands(eddn.get("reconnects"))
            )
        )
    writer = counters.get("writer")
    if isinstance(writer, Mapping):
        lines.append(
            tr(TIP_WRITER).format(
                thousands(writer.get("applied")), thousands(writer.get("failures")), thousands(writer.get("backlog"))
            )
        )
    if health.get("initial_import_active") is True:
        lines.append(tr(TIP_INITIAL_IMPORT))
    elif health.get("retention_ok") is False:
        lines.append(tr(TIP_RETENTION))
    listed = [job for job in jobs if _listed(job)]
    if listed:
        lines.append(tr(TIP_SOURCES))
        lines.extend(_job_line(job, health, now) for job in listed)
    if health.get("offline"):
        lines.append(tr(TIP_OFFLINE))
    if not health.get("jobs_enabled", True):
        lines.append(tr(TIP_JOBS_OFF))
    lines.append(tr(TIP_NO_BUTTON))
    lines.append(tr(TIP_CLICK))
    return {
        "level": level,
        "text": " · ".join(short),
        "tip": "\n".join(lines),
        "running": running,
        "sources": sources,
        "reasons": reasons,
    }


# la bande de la fiche consultée : quel système tu consultes, où tu es ; à ton arrivée, la fiche
# reste (décision 14) et le dit
CONSULTED = N_("Tu consultes {0}")
CONSULTED_AWAY = N_("Tu consultes {0} · tu es à {1}")
CONSULTED_HERE = N_("Tu es dans ce système")
BACK_TO_POSITION = N_("Revenir à ma position")
BACK_TO_POSITION_TIP = N_("L'écran Ici, qui suit toujours le système où tu es.")


def consulted_text(shown: str | None, position: str | None) -> str:
    """Describe the consulted system in relation to the commander's current position. Show just the consulted
    system when the position is unknown, or a local status when the names match.
    """
    if position and position == shown:
        return tr(CONSULTED_HERE)
    if position:
        return tr(CONSULTED_AWAY).format(shown or "?", position)
    return tr(CONSULTED).format(shown or "?")


def next_collections(health: Mapping[str, Any] | None, names: Sequence[str] = FRESH_SOURCES) -> dict[str, str]:
    """Pour chaque source, quand elle repassera (`_next_text`) : ce que l'écran Collecte et les tests lisent sans
    décoder l'infobulle."""
    health = health or {}
    jobs = {str(job.get("name")): job for job in health.get("jobs") or [] if isinstance(job, Mapping)}
    return {name: _next_text(jobs[name], health) for name in names if name in jobs}
