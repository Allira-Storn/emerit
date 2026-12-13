# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Stable Settings section keys, labels and display-only values."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from emerit import i18n
from emerit.app.faction_preview import Snapshot
from emerit.app.session_configuration import TermReceipt
from emerit.i18n import N_, Lang, tr

SECTION_KEY = "settings_section"

ADVANCED_CONFIGURATION_NOTE = N_(
    "Les chemins des fichiers, les adresses des services et les identifiants reconnus sont affichés "
    "pour le diagnostic. Les options de lancement et les variables EMERIT_* ont priorité sur les préférences."
)

_SESSION_BOOLEAN_KEYS = frozenset(
    {
        "offline_mode",
        "eddn_enabled",
        "keep_carrier_markets",
        "journal_backfill",
        "update_check",
        "update_install",
        "jobs_enabled",
    }
)

_SESSION_CONFIGURATION_GROUPS = (
    (
        "files",
        N_("Journaux et dossiers"),
        frozenset(
            {
                "journal_dir",
                "data_dir",
                "log_level",
                "journal_backfill",
                "journal_poll_seconds",
                "rules_file",
                "db_path",
                "log_dir",
            }
        ),
    ),
    (
        "network",
        N_("Réseau et EDDN"),
        frozenset(
            {
                "offline_mode",
                "eddn_enabled",
                "eddn_relay",
                "eddn_max_age_hours",
                "eddn_future_tolerance_seconds",
                "eddn_idle_reconnect_seconds",
                "bubble_radius_ly",
                "stronghold_carrier_names",
                "seed_url",
                "update_check",
                "update_install",
                "update_url",
                "http_min_interval_seconds",
            }
        ),
    ),
    (
        "markets",
        N_("Marchés"),
        frozenset(
            {
                "commodity_watchlist",
                "keep_carrier_markets",
                "market_radius_ly",
                "market_max_age_hours",
                "market_fresh_hours",
                "min_demand",
            }
        ),
    ),
    (
        "jobs",
        N_("Tâches"),
        frozenset(
            {
                "jobs_enabled",
                "candidates_interval_minutes",
                "markets_interval_hours",
                "powerplay_interval_hours",
                "sites_interval_days",
                "enrich_per_run",
            }
        ),
    ),
    (
        "history",
        N_("Historique et conservation"),
        frozenset({"market_history_days", "pp_sample_interval_minutes", "archive_days", "history_retention_days"}),
    ),
    ("profile", N_("Profil de jeu"), frozenset({"power", "required_pad", "mining_methods", "reference_system"})),
)
_SESSION_CONFIGURATION_GROUP_TITLES = {key: title for key, title, _members in _SESSION_CONFIGURATION_GROUPS}
_SESSION_CONFIGURATION_GROUP_TITLES["other"] = N_("Autres réglages")


def session_configuration_groups(keys: Sequence[str]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Place received keys without copying values or discarding unknown members."""
    received = tuple(keys)
    groups = []
    known = set()
    for group, _title, members in _SESSION_CONFIGURATION_GROUPS:
        known.update(members)
        placed = tuple(key for key in received if key in members)
        if placed:
            groups.append((group, placed))
    other = tuple(key for key in received if key not in known)
    if other:
        groups.append(("other", other))
    return tuple(groups)


def session_configuration_group_label(group: str, count: int, lang: Lang) -> str:
    """Name a category and its received pair count, never an active-service count."""
    title = _SESSION_CONFIGURATION_GROUP_TITLES.get(group, group)
    return f"{lang.tr(title)} ({lang.num(count)})"


_SESSION_DURATION_LABELS = {
    "eddn_max_age_hours": (N_("Âge maximal accepté des messages EDDN"), N_("heures")),
    "eddn_future_tolerance_seconds": (N_("Tolérance d’horodatage futur des messages EDDN"), N_("secondes")),
    "eddn_idle_reconnect_seconds": (N_("Inactivité EDDN avant reconnexion"), N_("secondes")),
    "market_history_days": (N_("Conservation de l’historique des marchés"), N_("jours")),
    "pp_sample_interval_minutes": (N_("Espacement des échantillons de l’historique Powerplay"), N_("minutes")),
    "archive_days": (N_("Journées complètes d’archives à rattraper"), N_("jours")),
    "history_retention_days": (N_("Conservation de l’historique des factions et des conflits"), N_("jours")),
    "journal_poll_seconds": (N_("Attente entre deux lectures des journaux"), N_("secondes")),
    "market_max_age_hours": (N_("Seuil des prix anciens et âge maximal du marché de comparaison"), N_("heures")),
    "market_fresh_hours": (N_("Seuil d’ancienneté des prix à confirmer"), N_("heures")),
    "http_min_interval_seconds": (N_("Espacement configuré des requêtes HTTP"), N_("secondes")),
    "candidates_interval_minutes": (N_("Intervalle configuré du calcul des destinations"), N_("minutes")),
    "markets_interval_hours": (N_("Intervalle configuré de lecture des marchés Ardent"), N_("heures")),
    "powerplay_interval_hours": (N_("Intervalle général configuré des relevés Powerplay"), N_("heures")),
    "sites_interval_days": (N_("Intervalle configuré de lecture des listes communautaires"), N_("jours")),
}

_SESSION_OTHER_LABELS = {
    "journal_dir": (N_("Dossier des journaux du jeu"), None),
    "data_dir": (N_("Dossier des données d’Emerit"), None),
    "offline_mode": (N_("Mode hors ligne"), None),
    "log_level": (N_("Niveau de détail du journal technique"), None),
    "eddn_enabled": (N_("Activation de la réception EDDN"), None),
    "eddn_relay": (N_("Adresse du relais EDDN"), None),
    "bubble_radius_ly": (N_("Rayon des observations autour de Sol"), N_("AL")),
    "commodity_watchlist": (N_("Liste configurée de marchandises suivies"), None),
    "keep_carrier_markets": (N_("Conservation des marchés de vaisseaux de joueurs ou d’escadron"), None),
    "journal_backfill": (N_("Import de l’historique des journaux"), None),
    "power": (N_("Puissance configurée"), None),
    "required_pad": (N_("Taille de pad requise"), None),
    "mining_methods": (N_("Méthodes de minage configurées"), None),
    "reference_system": (N_("Point de départ du profil"), None),
    "seed_url": (N_("Adresse du manifeste des données de départ"), None),
    "update_check": (N_("Vérification automatique de mise à jour"), None),
    "update_install": (N_("Installation automatique au démarrage (version installée)"), None),
    "update_url": (N_("Adresse du manifeste des mises à jour"), None),
    "market_radius_ly": (N_("Rayon configuré de lecture des marchés"), N_("AL")),
    "min_demand": (N_("Seuil de demande configuré"), None),
    "rules_file": (N_("Fichier de règles"), None),
    "jobs_enabled": (N_("Activation des tâches automatiques"), None),
    "enrich_per_run": (N_("Limite configurée de systèmes à compléter par passage"), None),
    "db_path": (N_("Fichier de base de données"), None),
    "log_dir": (N_("Dossier du journal technique"), None),
}


def _configuration_term_admitted(term: TermReceipt | None, lang: Lang) -> bool:
    return (
        isinstance(term, TermReceipt)
        and term.lang is lang
        and term.installed_code in {"fr", "en"}
        and term.family == "item"
        and term.key == "stronghold_carrier"
        and type(term.word) is str
        and bool(term.word)
        and type(term.tooltip) is str
    )


def session_configuration_label(
    key: str, lang: Lang, *, term: TermReceipt | None = None, chosen_in_window: bool = False
) -> str:
    """Explain received keys without resolving terms or changing their values."""
    if key == "stronghold_carrier_names":
        return (
            lang.tr("Noms reconnus : {0}").format(term.word) + "\n" + key
            if _configuration_term_admitted(term, lang)
            else key
        )
    metadata = _SESSION_DURATION_LABELS.get(key) or _SESSION_OTHER_LABELS.get(key)
    if metadata is None:
        return key
    title, unit = metadata
    suffix = f" ({lang.tr(unit)})" if unit is not None else ""
    label = f"{lang.tr(title)}{suffix}\n{key}"
    return label + "\n" + lang.tr("Choisi dans la fenêtre") if chosen_in_window is True else label


def session_configuration_tip(key: str, lang: Lang, *, term: TermReceipt | None = None) -> str:
    """Select only a canonical tooltip already acquired by the term owner."""
    return term.tooltip if key == "stronghold_carrier_names" and _configuration_term_admitted(term, lang) else ""


def session_configuration_value(key: str, raw: str, lang: Lang, *, built_in_rules: bool = False) -> str:
    """Localize built-in defaults and booleans without changing paths or the canonical copy."""
    if key == "rules_file" and built_in_rules and raw == N_("(règles embarquées)"):
        return lang.tr("(règles embarquées)")
    if key in _SESSION_BOOLEAN_KEYS:
        if raw == "True":
            return lang.tr("oui")
        if raw == "False":
            return lang.tr("non")
    return raw


def session_configuration_view(status: str, lang: Lang) -> dict[str, str]:
    """Describe a session observation without promoting an older receipt."""
    text = ""
    if status == "received":
        text = lang.tr("Valeurs lues à l'ouverture de cette vue.")
    elif status == "previous":
        text = lang.tr("Lecture indisponible. Les valeurs précédemment reçues restent affichées.")
    elif status == "unavailable":
        text = lang.tr("Configuration de session indisponible")
    return {
        "title": lang.tr("Configuration de session"),
        "status": text,
        "copy": lang.tr("Copier la configuration"),
        "copy_help": lang.tr("La copie complète conserve les valeurs techniques True/False."),
        "source_help": lang.tr(
            "La mention “Choisi dans la fenêtre” indique un choix appliqué depuis tes réglages mémorisés. "
            "Les autres sources ne sont pas déterminées."
        ),
    }


def session_configuration_copy_result(confirmed: bool, lang: Lang) -> str:
    """Name only the immediately checked copy of the displayed values."""
    return lang.tr("Configuration affichée copiée.") if confirmed else lang.tr("Copie non confirmée.")


def interface_language_view(active: str, status: str, choice: str, lang: Lang) -> dict[str, str]:
    """Name the active catalogue separately from a received durable choice."""
    current = lang.tr("Langue actuelle : {0}").format(i18n.LANGUAGES.get(active, active))
    result = ""
    if status == "saving":
        result = lang.tr("Enregistrement du choix…")
    elif status == "saved":
        text = (
            N_("Choix enregistré : {0}. Cette langue est déjà utilisée.")
            if choice == active
            else N_("Choix enregistré : {0}. Il sera appliqué au prochain lancement.")
        )
        result = lang.tr(text).format(i18n.LANGUAGES.get(choice, choice))
    elif status == "refused":
        result = lang.tr("Choix non enregistré.")
    elif status == "unconfirmed":
        result = lang.tr("Enregistrement non confirmé.")
    return {"current": current, "result": result}


FACTION_PREVIEW_HELP = N_(
    "Ces systèmes proviennent des données locales disponibles ; "
    "la liste peut ne pas couvrir toute la présence de cette faction. "
    "Cet aperçu ne confirme pas l'affiliation de ton escadron et ne modifie pas la saisie."
)


def faction_preview_view(snapshot: Snapshot, lang: Lang, *, include_rows: bool = False) -> dict[str, Any]:
    """Project the same dated facts for a compact preview and its RAM-only list."""

    def stamp(moment: datetime) -> str:
        local = moment.astimezone()
        return lang.date(local) + f" {local:%H:%M}"

    def age(seconds: float | None) -> str:
        if seconds is None:
            return lang.tr("Âge inconnu")
        if seconds < 3600:
            return lang.tr("{0} min").format(lang.num(round(seconds / 60)))
        if seconds < 172800:
            return lang.tr("{0} h").format(lang.num(round(seconds / 3600)))
        return lang.tr("{0} j").format(lang.num(round(seconds / 86400)))

    rows = []
    for row in snapshot.rows if include_rows else ():
        name = row.name or lang.tr("Système inconnu · identifiant {0}").format(str(row.address))
        date = stamp(row.observed) if row.observed is not None else lang.tr("Date inconnue")
        rows.append(
            {
                "address": row.address,
                "name": row.name,
                "cells": [
                    [name, name.casefold(), name],
                    [
                        date,
                        row.observed.timestamp() if row.observed is not None else None,
                        row.observed.isoformat() if row.observed is not None else None,
                    ],
                    [age(row.age_seconds), row.age_seconds],
                ],
            }
        )
    count = snapshot.count
    return {
        "name": lang.tr("Faction reconnue localement : {0}").format(snapshot.resolved)
        if count is not None
        else (
            lang.tr("Faction non reconnue dans les données locales.")
            if snapshot.status == "unrecognized"
            else lang.tr("Aperçu local indisponible.")
        ),
        "button": lang.ntr("Voir le système ({0})", "Voir les systèmes ({0})", count).format(lang.num(count))
        if count is not None
        else "",
        "title": lang.tr("Systèmes connus localement · {0}").format(snapshot.resolved or ""),
        "read_at": lang.tr("Données lues le {0} ; âges calculés à cet instant.").format(stamp(snapshot.read_at))
        if snapshot.read_at is not None
        else "",
        "help": lang.tr(FACTION_PREVIEW_HELP),
        "columns": [lang.tr("Système"), lang.tr("Présence relevée le"), lang.tr("Âge du relevé")],
        "rows": rows,
        "empty": lang.tr("Aucune présence dans les données locales reçues.") if count == 0 else "",
    }


FIXED_PENDING_WORDS = N_("saisis le système fixe au centre du rayon")
FIXED_LEFT_WORDS = N_("aucun système fixe saisi : le centre reste {0}")
FIXED_KEPT_WORDS = N_("ton point de départ")
SECTIONS = (
    ("profile", N_("Profil de jeu")),
    ("squadron", N_("Escadron")),
    ("discord", N_("Discord")),
    ("data", N_("Données")),
    ("application", N_("Application")),
    ("advanced", N_("Avancé")),
)


def section_key(value: str | None) -> str:
    """Recover unknown or obsolete navigation state without changing settings."""
    return value if value in dict(SECTIONS) else SECTIONS[0][0]


def section_title(key: str) -> str:
    """Return a translated section name; callers must use stable keys."""
    return tr(dict(SECTIONS)[key])


def auto_kept(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise saved card values to control values so leaving an unchanged field does not write."""
    return {name: list(value) if isinstance(value, tuple) else value for name, value in values.items()}


LANGUAGE_TIP = N_(
    "Langue de l'interface, appliquée au redémarrage. Chaque salon Discord a la sienne ({0}) "
    "; les termes du jeu se règlent à côté."
)

WEBHOOK_LANGUAGE_TIP = N_(
    "Tout ce qui part sur ce salon : partages, alertes, rapport épinglé (réécrit dans la "
    "nouvelle langue au prochain passage), message d'essai. Par défaut, la langue de ton "
    "client de jeu, lue dans ses journaux ; choisis-en une pour ce salon seulement. Les "
    "termes du jeu sont ceux du client de cette langue."
)

WEBHOOK_LANGUAGE_UNLINKED = N_("Relie d'abord ce salon : sa langue se règle ensuite (celle de ton jeu au départ).")

GAME_LANGUAGE_ITEM = N_("Celle de ton jeu ({0})")

GAME_LANGUAGE_UNKNOWN = N_("Celle de ton jeu (inconnue : {0})")

GAME_LANGUAGE_SET_WORDS = N_("messages {0} : dans la langue de ton jeu, en {1}")

GAME_LANGUAGE_REWRITE_WORDS = N_(
    "rapport {0} : réécriture en {1} demandée au prochain passage ; demande oubliée si Emerit ferme avant"
)

LANGUAGE_REWRITE_WORDS = N_(
    "rapport {0} : réécriture en {1} demandée au prochain passage ; demande oubliée si Emerit ferme avant"
)

LANGUAGE_SET_WORDS = N_("messages {0} : en {1}")

PREVIEW_LANGUAGE_WORDS = N_("Aperçu en {0}, langue du salon lors du calcul.")

GAME_TERMS_TIP = N_(
    "Les noms que le jeu affiche dans les tableaux, les listes et les fiches : états "
    "Powerplay et BGS, allégeances, gouvernements, économies, sécurité, pénalités de "
    "déstabilisation, marchandises, anneaux et corps, sites, outils de minage, effets, "
    "activités, avantages d'escadron, rangs de combat. L'autre langue apparaît en infobulle ;"
    " la recherche trouve les deux. Appliqué tout de suite ; les raisons et vérifications des"
    " Destinations, rangées avec le classement, se récrivent à son recalcul (quelques "
    "minutes, local). Ne change ni la langue de l'interface ni les messages Discord : chaque "
    "salon a sa langue, et les termes du client de cette langue ({0})."
)
