# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ligne de commande d'Emerit.

Phase A : `collect`, `backfill`, `status`, `snapshot-market`, `prune`, `config`.
Phase B : `sites`, `markets`, `powerplay-refresh`, `enrich`, `candidates`.
Phase C : `trials`, `sheet`, `backfill --rescan`.
Phase D : `ui` (application Qt avec collecte, tâches automatiques et guide temps réel).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, redirect_stdout
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from emerit import __version__
from emerit.config import ENRICH_MAX_PER_RUN, LOG_LEVELS, ConfigError, Settings, load_settings
from emerit.i18n import N_, tr
from emerit.logging_setup import configure_logging
from emerit.storage import collection_pass

EXIT_OFFLINE = 3
EXIT_PACED = 4  # passage réseau refusé : le précédent est trop récent (plancher partagé avec l'application)
ENRICH_CLI_MAX = ENRICH_MAX_PER_RUN


def _env_file_from_args(args: argparse.Namespace) -> Path | None:
    if args.no_env_file:
        return None
    if args.env_file:
        return Path(args.env_file)
    from_env = os.environ.get("EMERIT_ENV_FILE")
    if from_env is not None:
        return Path(from_env) if from_env.strip() else None
    return Path.cwd() / ".env"


def build_parser() -> argparse.ArgumentParser:
    from emerit.contribution import PERIODS  # les périodes du rapport personnel, comme l'écran Bilan

    parser = argparse.ArgumentParser(
        prog="emerit",
        description="Emerit : collecte locale (journaux, Market.json, EDDN) et recherche de candidats Undermining.",
    )
    parser.add_argument("--version", action="version", version=f"emerit {__version__}")
    parser.add_argument("--env-file", help="fichier .env à lire (défaut : ./.env s'il existe)")
    parser.add_argument("--no-env-file", action="store_true", help="ne lire aucun fichier .env")
    parser.add_argument("--data-dir", help="dossier de stockage d'Emerit (EMERIT_DATA_DIR)")
    parser.add_argument("--journal-dir", help="dossier des journaux du jeu, lecture seule (EMERIT_JOURNAL_DIR)")
    parser.add_argument("--log-level", choices=LOG_LEVELS, help="niveau de journalisation (EMERIT_LOG_LEVEL)")

    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="collecte en continu jusqu'à Ctrl+C")
    collect.add_argument("--duration", type=float, help="s'arrêter après N secondes")
    collect.add_argument("--no-eddn", action="store_true", help="ne pas écouter EDDN")
    collect.add_argument("--no-journal", action="store_true", help="ne pas lire les journaux")
    collect.add_argument("--no-backfill", action="store_true", help="ignorer l'historique des journaux")
    backfill = commands.add_parser("backfill", help="rattraper les journaux existants puis quitter")
    backfill.add_argument(
        "--rescan",
        action="store_true",
        help="relire tous les journaux depuis le début pour compléter les événements retenus"
        " (après une mise à jour d'Emerit), sans rejouer les observations",
    )
    commands.add_parser("status", help="afficher l'état de la base")
    commands.add_parser("snapshot-market", help="capturer Market.json maintenant")
    prune = commands.add_parser("prune", help="élaguer l'historique de marché ancien")
    prune.add_argument("--market-days", type=int, help="ancienneté conservée en jours (EMERIT_MARKET_HISTORY_DAYS)")
    prune.add_argument("--vacuum", action="store_true", help="compacter la base après élagage")
    commands.add_parser("config", help="afficher la configuration effective")

    sites = commands.add_parser("sites", help="importer les listes communautaires de sites (EDPM, EliteMining)")
    sites.add_argument("--no-resolve", action="store_true", help="ne pas résoudre les systèmes inconnus via Ardent")
    markets = commands.add_parser("markets", help="récupérer les acheteurs de voisinage via Ardent")
    markets.add_argument("--reference", help="système de référence (EMERIT_REFERENCE_SYSTEM)")
    markets.add_argument("--radius", type=float, help="rayon en AL, 500 au plus (EMERIT_MARKET_RADIUS_LY)")
    markets.add_argument("--max-days", type=float, help="ancienneté maximale des ordres en jours (défaut : 7)")
    markets.add_argument("--commodities", help="marchandises séparées par des virgules (défaut : liste interne)")
    refresh = commands.add_parser("powerplay-refresh", help="compléter l'état Powerplay des candidats via Spansh")
    refresh.add_argument("--max", type=int, default=100, help="nombre maximal de fiches à demander (défaut : 100)")
    refresh.add_argument(
        "--max-age-hours", type=float, default=48.0, help="rafraîchir aussi les états plus vieux que N h"
    )
    enrich = commands.add_parser(
        "enrich", help="dump Spansh d'un ou plusieurs systèmes : anneaux, hotspots, stations, marchés"
    )
    enrich.add_argument("systems", nargs="+", help="noms de systèmes")
    candidates = commands.add_parser("candidates", help="calculer et afficher la table des candidats Undermining")
    candidates.add_argument("--top", type=int, default=20, help="nombre de lignes affichées (défaut : 20)")
    candidates.add_argument(
        "--methods", help="méthodes de minage, séparées par des virgules : laser, abrasion, subsurface, core, planetary"
    )
    candidates.add_argument("--json", action="store_true", help="sortie JSON complète")
    candidates.add_argument("--no-store", action="store_true", help="ne pas enregistrer le résultat en base")
    candidates.add_argument("--commodities", help="ne considérer que ces marchandises (séparées par des virgules)")
    candidates.add_argument(
        "--enrich",
        type=int,
        default=0,
        metavar="N",
        help="avant de classer, compléter via Spansh les N meilleurs candidats sans anneaux ou sans marché",
    )
    trials = commands.add_parser("trials", help="sessions de minage, ventes et mérites dérivés de tes journaux")
    trials.add_argument("--system", help="ne montrer qu'un système")
    trials.add_argument("--limit", type=int, default=20, help="nombre de lignes par table (défaut : 20)")
    trials.add_argument("--json", action="store_true", help="sortie JSON")
    trials.add_argument("--rebuild", action="store_true", help="reconstruire les tables dérivées quoi qu'il arrive")
    sheet = commands.add_parser(
        "sheet", help="fiche d'essai d'un système : preuves, vérifications, essais, quoi faire sur place"
    )
    sheet.add_argument("system", nargs="+", help="nom du système")
    sheet.add_argument(
        "--methods", help="méthodes de minage, séparées par des virgules : laser, abrasion, subsurface, core, planetary"
    )
    sheet.add_argument("--json", action="store_true", help="sortie JSON")
    import_dump = commands.add_parser(
        "import-dump",
        help="importer le dump galactique Spansh (systèmes peuplés) autour du système de référence",
    )
    import_dump.add_argument("--file", help="dump déjà téléchargé (.json.gz) ; sinon téléchargement avec reprise")
    import_dump.add_argument("--radius", type=float, default=None, help="rayon en AL autour de la référence (700)")
    import_dump.add_argument("--url", default=None, help="adresse du dump (galaxy_populated.json.gz par défaut)")
    import_dump.add_argument("--center", help="coordonnées x,y,z du centre, si la référence est inconnue")
    import_dump.add_argument("--delete", action="store_true", help="supprimer le fichier téléchargé après import")
    import_dump.add_argument(
        "--factions-only",
        action="store_true",
        help="relire seulement la faction de chaque station et les états des factions (dump déjà sur le disque)",
    )
    penalties = commands.add_parser(
        "penalties", help="mémoriser les pénalités d'Undermining affichées par le jeu pour un système (SSP, BFP)"
    )
    penalties.add_argument("system", nargs="+", help="nom du système")
    penalties.add_argument("--ssp", help="System Strength Penalty affichée : standard, moderate, high, very high")
    penalties.add_argument("--bfp", help="Beyond Frontline Penalty affichée : standard, moderate, high, very high")
    penalties.add_argument("--note", help="remarque libre")
    penalties.add_argument("--clear", action="store_true", help="effacer les pénalités mémorisées")
    history_cmd = commands.add_parser(
        "history", help="historique des factions : puissances suivies, rattrapage par les archives EDDN"
    )
    history_actions = history_cmd.add_subparsers(dest="action", required=True)
    history_actions.add_parser("status", help="puissances suivies, taille de leur zone, journées rattrapées")
    history_actions.add_parser(
        "catch-up", help="suivre ta puissance, recalculer les zones et rattraper les journées d'archive manquantes"
    )
    track_cmd = history_actions.add_parser(
        "track", help="suivre aussi la zone d'une autre puissance (sur confirmation)"
    )
    track_cmd.add_argument("power", nargs="+", help="nom de la puissance")
    track_cmd.add_argument("--yes", action="store_true", help="confirmer sans question")
    untrack_cmd = history_actions.add_parser("untrack", help="ne plus suivre une puissance (son historique reste)")
    untrack_cmd.add_argument("power", nargs="+", help="nom de la puissance")
    strategy_cmd = commands.add_parser(
        "strategy", help="tableau de bord Powerplay et BGS : où défendre, où attaquer, où pousser ta faction"
    )
    strategy_cmd.add_argument("--limit", type=int, default=5, help="cartes par section (0 : toutes)")
    strategy_cmd.add_argument("--window", type=int, help="fenêtre de la déstabilisation récente, en heures (6, 24, 72)")
    strategy_cmd.add_argument("--radius", type=float, help="rayon d'action autour du départ, en années-lumière")
    strategy_cmd.add_argument("--faction", help="faction suivie (par défaut celle de ton escadron)")
    strategy_cmd.add_argument("--json", action="store_true", help="sortie JSON")
    strategy_actions = strategy_cmd.add_subparsers(dest="action")
    show_cmd = strategy_actions.add_parser("show", help="fiche d'un système : pourquoi il compte, que faire")
    show_cmd.add_argument("name", nargs="+", help="nom du système")
    for verb, text in (
        ("squad", "cible d'escadron : partagée dans les messages Discord Powerplay, toujours montrée, suivie"),
        ("perso", "cible perso : toujours montrée et suivie, jamais partagée"),
        ("drop", "retirer un système des cibles"),
        ("pin", "ancien nom de « squad »"),
        ("unpin", "ancien nom de « drop »"),
    ):
        verb_cmd = strategy_actions.add_parser(verb, help=text)
        verb_cmd.add_argument("name", nargs="+", help="nom du système")
    target_cmd = strategy_actions.add_parser("target", help="cibler une puissance (les listes d'attaque s'y tiennent)")
    target_cmd.add_argument("name", nargs="+", help="nom de la puissance")
    target_cmd.add_argument("--track", action="store_true", help="suivre aussi l'historique de sa zone")
    target_cmd.add_argument("--yes", action="store_true", help="confirmer le suivi sans question")
    untarget_cmd = strategy_actions.add_parser("untarget", help="ne plus cibler une puissance")
    untarget_cmd.add_argument("name", nargs="+", help="nom de la puissance")
    share_cmd = commands.add_parser(
        "share",
        help="partager une synthèse, une carte de l'écran Stratégie ou ton rapport personnel sur un webhook Discord",
    )
    share_cmd.add_argument(
        "what",
        choices=["powerplay", "bgs", "system", "alerts", "report", "activity"],
        help="synthèse Powerplay, BGS, un système ; « alerts » et « report » : aperçu des envois automatiques ;"
        " « activity » : ton rapport personnel (écran Bilan), sur le webhook Bilan",
    )
    share_cmd.add_argument("name", nargs="*", help="nom du système (avec « system »), powerplay ou bgs (« report »)")
    share_cmd.add_argument("--card", choices=["powerplay", "bgs"], help="la carte à partager, si le système en a deux")
    share_cmd.add_argument(
        "--period",
        choices=list(PERIODS),
        default=None,
        help="période du rapport personnel : aujourd'hui, hier, dernières 24 h, depuis le tick, cycle précédent, 7 ou"
        " 30 jours ; par défaut la période du bilan (celle de l'écran Bilan), à défaut depuis le tick",
    )
    share_cmd.add_argument("--targets", action="store_true", help="rapport personnel limité aux cibles de l'escadron")
    share_cmd.add_argument(
        "--part",
        choices=["powerplay", "bgs"],
        default=None,
        help="partie du bilan sur son salon personnel dédié ; sans ce choix, ancien Bilan mixte",
    )
    share_cmd.add_argument(
        "--lang",
        choices=["fr", "en"],
        default=None,
        help="langue du message : par défaut celle du salon (Réglages › Partage Discord), à défaut celle de"
        " l'interface",
    )
    share_cmd.add_argument("--dry-run", action="store_true", help="montrer le message sans l'envoyer")
    share_cmd.add_argument("--yes", action="store_true", help="envoyer sans question")
    seed_cmd = commands.add_parser("seed", help="base de départ : la construire depuis le dump, ou la télécharger")
    seed_actions = seed_cmd.add_subparsers(dest="action", required=True)
    seed_build = seed_actions.add_parser("build", help="construire seed.sqlite3.gz et seed.json depuis un dump Spansh")
    seed_build.add_argument("--dump", required=True, help="dump galactique déjà téléchargé (.json.gz)")
    seed_build.add_argument("--out", required=True, help="dossier de sortie")
    seed_build.add_argument("--community-db", help="base Emerit dont reprendre les observations publiques EDDN")
    seed_build.add_argument("--public-archives", help="dossier des archives quotidiennes publiques EDDN")
    seed_build.add_argument("--center", default=None, help="coordonnées x,y,z du centre (Sol par défaut)")
    seed_build.add_argument("--radius", type=float, default=None, help="rayon en AL (800)")
    seed_install = seed_actions.add_parser(
        "install", help="installer une base de départ reçue en fichier (seed.sqlite3.gz, avec seed.json à côté)"
    )
    seed_install.add_argument("file", help="seed.sqlite3.gz, seed.json ou le dossier qui les contient")
    seed_install.add_argument("--force", action="store_true", help="remplacer une base qui contient déjà des systèmes")
    seed_fetch = seed_actions.add_parser("fetch", help="télécharger et installer la base de départ (base vide)")
    seed_fetch.add_argument("--url", default=None, help="adresse du manifeste (EMERIT_SEED_URL par défaut)")
    seed_fetch.add_argument("--force", action="store_true", help="remplacer une base qui contient déjà des systèmes")
    update_cmd = commands.add_parser("update", help="vérifier si une nouvelle version d'Emerit est publiée")
    update_cmd.add_argument("--url", default=None, help="adresse de latest.json (EMERIT_UPDATE_URL par défaut)")
    update_cmd.add_argument(
        "--download", action="store_true", help="télécharger l'installeur (empreinte vérifiée), sans le lancer"
    )
    ui = commands.add_parser("ui", help="ouvrir l'application : collecte, tâches automatiques, écran Ici en temps réel")
    ui.add_argument("--no-eddn", action="store_true", help="ne pas écouter EDDN")
    ui.add_argument("--no-journal", action="store_true", help="ne pas lire les journaux")
    ui.add_argument("--smoke", type=float, metavar="S", help="ouvrir puis quitter après S secondes (test)")
    return parser


def settings_from_args(args: argparse.Namespace) -> Settings:
    overrides: dict[str, str | None] = {
        "EMERIT_DATA_DIR": args.data_dir,
        "EMERIT_JOURNAL_DIR": args.journal_dir,
        "EMERIT_LOG_LEVEL": args.log_level,
    }
    if getattr(args, "no_backfill", False) or getattr(args, "no_journal", False):
        overrides["EMERIT_JOURNAL_BACKFILL"] = "false"
    if getattr(args, "no_eddn", False):
        overrides["EMERIT_EDDN_ENABLED"] = "false"
    if getattr(args, "reference", None):
        overrides["EMERIT_REFERENCE_SYSTEM"] = args.reference
    if getattr(args, "radius", None) is not None:
        overrides["EMERIT_MARKET_RADIUS_LY"] = str(args.radius)
    return load_settings(_env_file_from_args(args), overrides)


# commandes qui ne peuvent rien sans puissance : la configuration, la base ou les journaux doivent la donner
NEEDS_POWER = frozenset(
    {"candidates", "trials", "sheet", "powerplay-refresh", "enrich", "penalties", "history", "strategy", "share"}
)


def complete_profile(settings: Settings) -> Settings:
    """Puissance et lieu de départ effectifs : configuration, choix mémorisé en base, journaux, siège (D163)."""
    from emerit import profile
    from emerit.rules import load_rules
    from emerit.storage import db

    conn = None
    if settings.db_path.is_file():
        try:
            conn = db.connect_readonly(settings.db_path)
        except Exception:  # noqa: BLE001 - une base illisible ne bloque pas la résolution
            conn = None
    try:
        return profile.complete(settings, load_rules(settings.rules_file), conn)
    finally:
        if conn is not None:
            conn.close()


def install_terms(settings: Settings) -> str:
    """Les termes du jeu du terminal (décision 3) : le réglage de la fenêtre (méta `ui:game_terms`), à défaut le
    français, la langue de la ligne de commande, qui n'installe aucune traduction. Rend la langue posée."""
    from emerit import terms
    from emerit.storage import db, repo

    stored = None
    if settings.db_path.is_file():
        try:
            conn = db.connect_readonly(settings.db_path)
        except Exception:  # noqa: BLE001 - une base illisible ne bloque pas la commande
            conn = None
        if conn is not None:
            try:
                stored = repo.get_meta(conn, f"ui:{terms.SETTING_KEY}")
            except Exception:  # noqa: BLE001 - une base sans table meta : les termes français
                stored = None
            finally:
                conn.close()
    return terms.install(terms.resolve(terms.parse_choice(stored), None))


def _format_summary(summary: dict[str, Any]) -> list[str]:
    lines = []
    for key, value in summary.items():
        if isinstance(value, dict):
            lines.append(f"{key}:")
            for sub_key, sub_value in value.items():
                lines.append(f"  {sub_key}: {sub_value}")
        else:
            lines.append(f"{key}: {value}")
    return lines


def cmd_status(settings: Settings) -> int:
    from emerit.storage import db, repo

    try:
        conn = db.connect_readonly(settings.db_path)
    except FileNotFoundError:
        print(f"aucune base à {settings.db_path} : lancer `emerit collect` d'abord")
        return 1
    try:
        summary = repo.status_summary(conn)
    finally:
        conn.close()
    summary["db_path"] = str(settings.db_path)
    summary["db_size_bytes"] = settings.db_path.stat().st_size
    for line in _format_summary(summary):
        print(line)
    return 0


def cmd_prune(settings: Settings, market_days: int | None, vacuum: bool) -> int:
    from emerit.storage import db, repo, usage

    days = market_days if market_days is not None else settings.market_history_days
    identity = usage.database_identity(settings.db_path)
    if identity is None:
        print(f"aucune base à {settings.db_path}")
        return 1
    conn = db.connect_initialized(settings.db_path, expected_identity=identity)
    try:
        conn.execute("BEGIN IMMEDIATE")
        removed = repo.prune_market_observations(conn, days)
        conn.execute("COMMIT")
        if vacuum:
            conn.execute("VACUUM")
    finally:
        conn.close()
    print(f"{removed} observations de marché de plus de {days} jours supprimées")
    return 0


# --- phase B ----------------------------------------------------------------------------------------


def _open_database(settings: Settings) -> sqlite3.Connection:
    from emerit.storage import db

    return db.connect_initialized(settings.db_path)


def _client(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    before_request: Callable[[], None] | None = None,
    request_ids: list[int] | None = None,
):
    from emerit.net import HttpClient
    from emerit.storage import repo

    def log_request(entry: dict[str, Any]) -> None:
        request_id = repo.record_source_request(
            conn,
            entry["requested_at"],
            entry["method"],
            entry["host"],
            entry["path"],
            entry["status"],
            entry["bytes"],
            entry["duration_ms"],
            entry.get("error"),
        )
        if request_ids is not None and not conn.in_transaction:
            request_ids.append(request_id)

    return HttpClient(settings, request_log=log_request, before_request=before_request)


def _rules(settings: Settings):
    from emerit.rules import load_rules

    return load_rules(settings.rules_file)


def _departure(conn: sqlite3.Connection, settings: Settings, rules: Any, now: datetime) -> tuple[str, str]:
    """Ton point de départ et son origine, le calcul de la fenêtre (`profile.departure`) : le système choisi dans
    Destinations, sinon ta position, le dernier système de tes journaux en base (rejoués comme à l'ouverture de la
    fenêtre, seulement quand aucun départ n'est choisi), sinon celui du profil. Il sert l'écran Stratégie et le
    périmètre des envois Discord, comme dans la fenêtre."""
    from emerit import profile
    from emerit.app.live import LiveTracker
    from emerit.storage import repo

    chosen = (repo.get_meta(conn, "ui:reference_system") or "").strip()
    live = None if chosen else LiveTracker.last_system(conn, settings, rules, lambda: now)
    return profile.departure(chosen, live, settings, rules)


def _zone_extras(conn: sqlite3.Connection) -> set[int]:
    """Ce que la zone de ta puissance suit en plus, comme la tâche d'historique de l'application : les systèmes de la
    faction de l'écran Stratégie et de celle des messages Discord (décision 8), et tes cibles système."""
    from emerit import alerts, strategy

    return strategy.zone_extras(conn, strategy.followed_faction(conn)[1], alerts.discord_faction(conn)[1])


def _fmt_delta(delta: timedelta) -> str:
    minutes = max(1, round(delta.total_seconds() / 60))
    return f"{minutes} min" if minutes < 120 else f"{minutes // 60} h"


def _report_paced(name: str, floor: timedelta, wait: timedelta) -> int:
    print(
        f"passage « {name} » fait il y a {_fmt_delta(floor - wait)} : le prochain est permis dans {_fmt_delta(wait)}"
        f" (plancher de {_fmt_delta(floor)} entre deux passages, le même que dans l'application)"
    )
    return EXIT_PACED


@contextmanager
def _cli_collection(settings, conn, name, *, request_ids=None, clock=None):
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.storage import repo

    with collection_pass.reserve(
        settings.db_path,
        conn,
        name,
        NETWORK_FLOORS[name],
        clock or (lambda: datetime.now(UTC)),
        lambda: repo.collection_result(conn, name).finished,
        trigger="cli",
    ) as attempt:
        yield _client(settings, conn, before_request=attempt.dispatch, request_ids=request_ids), attempt


def _collection_wait(name: str, paced: collection_pass.CollectionPaced) -> int:
    from emerit.app.jobs import NETWORK_FLOORS

    if paced.running:
        print(f"collecte « {name} » déjà en cours pour ce profil")
        return EXIT_PACED
    return _report_paced(name, NETWORK_FLOORS[name], paced.wait)


def cmd_sites(settings: Settings, resolve: bool) -> int:
    from emerit.sources.community import import_sites

    if settings.offline_mode:
        print("mode hors ligne : import des listes impossible")
        return EXIT_OFFLINE
    conn = _open_database(settings)
    try:
        with _cli_collection(settings, conn, "sites") as (client, _attempt):
            counts = import_sites(conn, client, settings, _rules(settings), resolve=resolve)
    except collection_pass.CollectionPaced as exc:
        return _collection_wait("sites", exc)
    finally:
        conn.close()
    for source, count in counts.items():
        print(f"{source}: {count}")
    return 0


def cmd_markets(settings: Settings, max_days: float | None, commodities: str | None) -> int:
    from emerit.catalog import commodity_symbol
    from emerit.sources.ardent import market_commodities, refresh_markets, resolve_system

    if settings.offline_mode:
        print("mode hors ligne : aucune requête vers Ardent")
        return EXIT_OFFLINE
    names = (
        tuple(commodity_symbol(part) for part in commodities.split(",") if part.strip())
        if commodities is not None
        else market_commodities(settings.mining_methods)
    )
    if not names:
        print("aucune marchandise précisée")
        return 1
    conn = _open_database(settings)
    try:
        with _cli_collection(settings, conn, "markets") as (client, attempt):
            if resolve_system(conn, client, settings.reference_system) is None:
                attempt.success = False
                print(f"système de référence inconnu d'Ardent : {settings.reference_system}")
                return 1
            counts = refresh_markets(
                conn,
                client,
                settings,
                names,
                reference=settings.reference_system,
                radius=min(settings.market_radius_ly, 500.0),
                max_days=max_days if max_days is not None else 7.0,
                min_volume=1,  # toute station qui cote la marchandise l'achète en entier (demand_limits_sale)
            )
    except collection_pass.CollectionPaced as exc:
        return _collection_wait("markets", exc)
    finally:
        conn.close()
    total = 0
    for commodity, count in counts.items():
        print(f"{commodity}: {count} ordres")
        total += count
    print(
        f"{total} ordres reçus autour de {settings.reference_system} ({min(settings.market_radius_ly, 500.0):.0f} AL)"
    )
    return 0


def cmd_powerplay_refresh(settings: Settings, max_requests: int, max_age_hours: float) -> int:
    from emerit.candidates import age_hours
    from emerit.sources.spansh import refresh_powerplay

    if settings.offline_mode:
        print("mode hors ligne : aucune requête vers Spansh")
        return EXIT_OFFLINE
    from emerit.storage import repo

    now = datetime.now(UTC)
    conn = _open_database(settings)
    try:
        with _cli_collection(settings, conn, "powerplay") as (client, attempt):

            def due(row, moment):
                return row[1] is None or (age_hours(moment, row[1]) or 0.0) > max_age_hours

            stale = [int(row[0]) for row in repo.powerplay_site_rows(conn) if due(row, now)]
            print(
                f"{len(stale)} systèmes candidats sans état Powerplay récent ;"
                f" {max(0, min(len(stale), max_requests))} fiches demandées au plus"
            )

            def request_if(address):
                return any(due(row, datetime.now(UTC)) for row in repo.powerplay_site_rows(conn, address))

            done = refresh_powerplay(conn, client, settings, stale, max_requests=max_requests, request_if=request_if)
            attempt.summary = f"{done} fiches Spansh appliquées"
    except collection_pass.CollectionPaced as exc:
        return _collection_wait("powerplay", exc)
    except collection_pass.CollectionUnavailable as exc:
        print(str(exc))
        return 1
    finally:
        conn.close()
    print(f"{done} fiches Spansh appliquées")
    return 0


class _DumpAlreadyAvailable(Exception):
    """The requested system was enriched locally while the command waited."""


def cmd_enrich(settings: Settings, names: list[str]) -> int:
    from emerit.sources.ardent import resolve_system
    from emerit.sources.spansh import ENRICH_VALID_DAYS, enrich_system
    from emerit.storage import repo

    if settings.offline_mode:
        print("mode hors ligne : aucune requête vers Spansh")
        return EXIT_OFFLINE
    now = datetime.now(UTC)
    if len(names) > ENRICH_CLI_MAX:
        print(f"{len(names)} systèmes demandés : les {ENRICH_CLI_MAX} premiers seulement (une fiche Spansh chacun)")
        names = names[:ENRICH_CLI_MAX]
    conn = _open_database(settings)
    failures = 0
    try:
        with ExitStack() as passes:
            client = None
            for name in names:
                local = repo.system_by_name(conn, name)
                address = int(local["system_address"]) if local is not None else None
                recent = address is not None and repo.enriched_recently(conn, address, now, ENRICH_VALID_DAYS)
                if recent:
                    print(f"{name} ({address}): enrichi il y a moins de {ENRICH_VALID_DAYS} jours, rien demandé")
                    continue
                if client is None:
                    client, attempt = passes.enter_context(_cli_collection(settings, conn, "enrich"))
                if address is None:
                    address = resolve_system(conn, client, name)
                    if address is None:
                        print(f"{name}: système inconnu")
                        attempt.success = False
                        failures += 1
                        continue
                    recent = repo.enriched_recently(conn, address, now, ENRICH_VALID_DAYS)

                def still_needed(target=address):
                    if repo.enriched_recently(conn, target, datetime.now(UTC), ENRICH_VALID_DAYS):
                        raise _DumpAlreadyAvailable

                if not recent:
                    previous_requests = attempt.requests
                    try:
                        counts = enrich_system(conn, client, settings, address, before_send=still_needed)
                    except _DumpAlreadyAvailable:
                        recent = True
                        if attempt.requests > previous_requests:
                            attempt.success = False
                if recent:
                    print(f"{name} ({address}): fiche de moins de {ENRICH_VALID_DAYS} jours disponible localement")
                    continue
                summary = ", ".join(
                    f"{key.replace('upsert_', '').replace('record_', '')} {value}"
                    for key, value in sorted(counts.items())
                )
                print(f"{name} ({address}): {summary or 'rien'}")
    except collection_pass.CollectionPaced as exc:
        return _collection_wait("enrich", exc)
    finally:
        conn.close()
    return 1 if failures else 0


@dataclass(frozen=True)
class _CliRanking:
    result: list[Any]
    rows: Any  # Repeatable owned spool; the enclosing command closes it.
    receipt: Any
    context: dict[str, Any]
    selection: Any
    role_fingerprint: str | None
    methods: frozenset[str]
    moment: datetime


def _cli_ranking_inputs(conn, settings, rules, moment, allowed, chosen, projection):
    """Receive the roles, legacy fallback and choices actually used by CLI."""
    from emerit import candidates, market_selection, ranking_admission, ship_role_reader
    from emerit.storage import repo

    selection = market_selection.load(conn)
    activities = repo.chosen_activities(conn, candidates.DEFAULT_ACTIVITIES)
    needs_fleet = candidates.requires_fleet(activities)
    roles = (
        ship_role_reader.load(conn, settings, rules, moment, methods=chosen) if needs_fleet else ship_role_reader.UNUSED
    )
    contexts = candidates._calculation_contexts(roles)
    fleet = candidates._fleet_contexts(roles)
    effective = candidates.ranking_mining_methods(roles, contexts, rules, chosen, chosen, fleet)
    legacy = None
    if needs_fleet and not contexts:
        ships = repo.fleet(conn)
        legacy = {"ships": ships, "mining_capacity": repo.mining_capacity(conn, ships)}
    context = ranking_admission.make_context(
        settings,
        rules,
        roles={"snapshot": roles, "legacy": legacy},
        market_selection=selection,
        terms=projection.terms_code,
        prose={"language": projection.lang.code, "version": projection.version},
        reference_system=settings.reference_system,
        activities=activities,
        methods=effective,
        evaluation={"commodities": allowed, "methods_argument": chosen},
    )
    return context, roles, selection, effective


def _cli_capture_ranking(origin, settings, rules, allowed, chosen, projection, limits, spool_scope) -> _CliRanking:
    from emerit import candidates, ranking_admission

    moment = datetime.now(UTC)
    with origin.open_reader() as reader:
        context, roles, selection, effective = _cli_ranking_inputs(
            reader.connection,
            settings,
            rules,
            moment,
            allowed,
            chosen,
            projection,
        )
        capture = ranking_admission.begin_capture(
            origin,
            reader,
            settings,
            rules,
            context=context,
            snapshot_at=moment.isoformat(),
            limits=limits,
            projection_version=candidates.RANKING_PROJECTION_VERSION,
        )
        result = candidates.generate(
            reader.connection,
            settings,
            rules,
            now=moment,
            commodities=allowed,
            methods=chosen,
            reference_system=settings.reference_system,
            terms_lang=projection.terms_code,
            selection=selection,
            role_snapshot=roles,
        )
        rows = spool_scope.enter_context(candidates.spool_ranking(result, projection, settings=settings, summary=True))
        receipt = ranking_admission.seal_capture(capture, rows)
    return _CliRanking(
        result, rows, receipt, context, selection, candidates.ranking_role_fingerprint(roles), effective, moment
    )


def _cli_ranking_current(origin, ranking, settings, rules, allowed, chosen, projection, *, own_bookkeeping=0) -> bool:
    """Check a command-owned decision interval, never a cached or stored flag."""
    from emerit.storage import repo

    current = ranking.receipt.capture.current
    before = origin.check_writer(origin.writer)
    context, _roles, _selection, _methods = _cli_ranking_inputs(
        origin.writer,
        settings,
        rules,
        ranking.moment,
        allowed,
        chosen,
        projection,
    )
    return (
        context == ranking.context
        and before == replace(current.timeline, total_changes=current.timeline.total_changes + own_bookkeeping)
        and repo.candidate_head_token(origin.writer, max_parameters_bytes=current.limits.max_parameters_bytes)
        == current.head
        and origin.check_writer(origin.writer) == before
    )


class _RankedTargetRetired(Exception):
    """A command's ranking changed before its next outbound request."""


def _enrich_cli_ranking(origin, ranking, settings, rules, allowed, chosen, projection, limit, notice) -> bool:
    """Return whether any request was sent and a new ranking must be captured."""
    from emerit.sources.spansh import ENRICH_VALID_DAYS, RETIRED_RETRY, enrich_system
    from emerit.storage import repo

    conn = origin.writer
    targets = []
    for candidate in ranking.result:
        address = candidate.system_address
        if (
            candidate.needs_enrichment
            and address is not None
            and not repo.enriched_recently(conn, address, ranking.moment, ENRICH_VALID_DAYS)
            and not repo.empty_dump_recently(conn, address, ranking.moment, ENRICH_VALID_DAYS)
        ):
            targets.append((address, candidate.system_name))
            if len(targets) >= min(limit, ENRICH_CLI_MAX):
                break
    if not targets:
        return False
    request_ids: list[int] = []
    empty_records = 0

    def check_target():
        if repo.empty_dump_recently(conn, address, datetime.now(UTC), ENRICH_VALID_DAYS) or not _cli_ranking_current(
            origin,
            ranking,
            settings,
            rules,
            allowed,
            chosen,
            projection,
            own_bookkeeping=len(request_ids) + empty_records,
        ):
            raise _RankedTargetRetired

    try:
        with _cli_collection(settings, conn, "enrich", request_ids=request_ids) as (client, attempt):
            try:
                for address, name in targets:
                    previous_requests = attempt.requests
                    check_target()
                    counts = enrich_system(conn, client, settings, address, before_send=check_target)
                    if not counts and repo.empty_dump_recently(conn, address, datetime.now(UTC), ENRICH_VALID_DAYS):
                        # One address-specific write records a confirmed empty dump. Any other write retires the pass.
                        empty_records += 1
                    notice(f"enrichi : {name} ({sum(counts.values())} enregistrements)")
            except _RankedTargetRetired:
                if attempt.requests > previous_requests:
                    attempt.success = False
                    attempt.summary = tr(RETIRED_RETRY)
                notice("classement daté : fin du lot d'enrichissement")
            return attempt.started is not None
    except collection_pass.CollectionPaced as exc:
        # The command still displays its local ranking when another pass owns the network.
        _collection_wait("enrich", exc)
        return False


def cmd_candidates(
    settings: Settings,
    top: int,
    as_json: bool,
    store_result: bool,
    commodities: str | None = None,
    enrich_top: int = 0,
    methods: str | None = None,
) -> int:
    from emerit import candidates as engine
    from emerit import market_selection, rank_prose, ranking_admission, ship_role_reader, terms
    from emerit import trials as trial_engine
    from emerit.catalog import commodity_symbol
    from emerit.storage import ranking_origin, repo

    allowed = (
        frozenset(commodity_symbol(part) for part in commodities.split(",") if part.strip()) if commodities else None
    )
    chosen = _methods(settings, methods)
    conn = _open_database(settings)
    spool_scope = ExitStack()

    def notice(message):
        print(message, file=sys.stderr if as_json else sys.stdout)

    try:
        configured, rules = deepcopy(settings), deepcopy(_rules(settings))
        projection = rank_prose.canonical(terms.current())
        limits = ranking_admission.RankingLimits(
            engine.RANKING_MAX_ROWS,
            engine.RANKING_MAX_ROW_BYTES,
            engine.RANKING_MAX_SPOOL_BYTES,
            engine.RANKING_MAX_PARAMETERS_BYTES,
        )
        trial_engine.ensure_derived(conn, configured, rules)
        repo.initialize_candidate_head_revision(
            conn,
            max_runs=engine.RANKING_MAX_HISTORY_RUNS,
            max_parameters_bytes=engine.RANKING_MAX_PARAMETERS_BYTES,
            max_history_bytes=engine.RANKING_MAX_HISTORY_BYTES,
        )
        with ranking_origin.open_origin(conn) as origin:
            ranking = _cli_capture_ranking(origin, configured, rules, allowed, chosen, projection, limits, spool_scope)
            if enrich_top > 0:
                if configured.offline_mode:
                    notice("mode hors ligne : enrichissement ignoré")
                elif not _cli_ranking_current(origin, ranking, configured, rules, allowed, chosen, projection):
                    notice("classement daté : enrichissement ignoré")
                else:
                    with redirect_stdout(sys.stderr if as_json else sys.stdout):
                        attempted = _enrich_cli_ranking(
                            origin, ranking, configured, rules, allowed, chosen, projection, enrich_top, notice
                        )
                    if attempted:
                        trial_engine.ensure_derived(conn, configured, rules)
                        spool_scope.close()
                        ranking = _cli_capture_ranking(
                            origin, configured, rules, allowed, chosen, projection, limits, spool_scope
                        )

            current = _cli_ranking_current(origin, ranking, configured, rules, allowed, chosen, projection)
            if store_result:

                def check_context(target):
                    actual, _roles, _selection, _effective = _cli_ranking_inputs(
                        target,
                        configured,
                        rules,
                        ranking.moment,
                        allowed,
                        chosen,
                        projection,
                    )
                    if actual != ranking.context:
                        raise engine.CandidateSelectionChanged("The CLI evaluation context changed")

                _run_id, publication = engine.store_received(
                    conn,
                    configured,
                    ranking.rows,
                    {
                        "required_pad": configured.required_pad,
                        "min_demand": configured.min_demand,
                        "market_max_age_hours": configured.market_max_age_hours,
                        "reference_system": configured.reference_system,
                        "rules_reference_date": rules.reference_date,
                        "mining_methods": sorted(ranking.methods),
                        "activities": ranking.context["activities"],
                        engine.TERMS_PARAMETER: projection.terms_code,
                        market_selection.PARAMETER: ranking.selection.stamp,
                    },
                    configured.reference_system,
                    receipt=ranking.receipt,
                    current_context=ranking.context,
                    expected_selection_stamp=ranking.selection.stamp,
                    expected_role_fingerprint=ranking.role_fingerprint,
                    prose=projection,
                    precondition=check_context,
                )
                current = publication.current and origin.check_writer(conn) == publication.timeline
            if not current:
                if as_json:
                    print("classement JSON indisponible : actualité non établie", file=sys.stderr)
                    return 1
                notice(f"Classement calculé le {ranking.receipt.capture.snapshot_at} · actualité inconnue.")
            result = ranking.result
            if as_json:
                from emerit.score import project_candidate_mining_details

                print(
                    json.dumps(
                        [project_candidate_mining_details(c.as_row()) for c in result],
                        ensure_ascii=False,
                        indent=1,
                        allow_nan=False,
                    )
                )
            elif not result:
                print("aucun candidat : importer des sites (`emerit sites`) ou laisser la collecte tourner")
            else:
                print(engine.render(result, top=top, now=ranking.moment))
    except (
        ranking_admission.RankingAdmissionError,
        ranking_origin.RankingOriginError,
        repo.CandidateWriteError,
        ship_role_reader.RoleReadFailure,
        trial_engine.DerivationSnapshotChanged,
        engine.CandidateSelectionChanged,
        engine.RankingCapacityExceeded,
        engine.RankingSpoolError,
        sqlite3.Error,
    ):
        print("classement indisponible : capture ou stockage non reçu", file=sys.stderr)
        return 1
    finally:
        spool_scope.close()
        conn.close()
    return 0


# --- phase C ----------------------------------------------------------------------------------------


def _resolve_address(settings: Settings, conn: sqlite3.Connection, name: str) -> int | None:
    """Adresse d'un système par son nom : base locale, sites importés, puis Ardent si le réseau est permis."""
    from emerit.storage import repo

    row = repo.system_by_name(conn, name)
    if row is not None:
        return int(row["system_address"])
    site = conn.execute(
        "SELECT system_address FROM site_catalog WHERE system_name = ? COLLATE NOCASE"
        " AND system_address IS NOT NULL LIMIT 1",
        (name,),
    ).fetchone()
    if site is not None:
        return int(site[0])
    if settings.offline_mode:
        return None
    from emerit.sources.ardent import resolve_system

    return resolve_system(conn, _client(settings, conn), name)


def cmd_trials(settings: Settings, system: str | None, limit: int, as_json: bool, rebuild: bool) -> int:
    from emerit import mining_loops
    from emerit import trials as engine

    conn = _open_database(settings)
    try:
        rules = _rules(settings)
        engine.ensure_derived(conn, settings, rules, force=rebuild)
        address = None
        if system:
            address = _resolve_address(settings, conn, system)
            if address is None:
                print(f"système inconnu : {system}")
                return 1
        sessions = engine.list_sessions(conn, address, limit=limit)
        sales = engine.list_sales(conn, address, limit=limit)
        summary = engine.summarize(conn, address)
        loops = mining_loops.rows(mining_loops.measure(conn, rules), rules, address, limit=limit)
    finally:
        conn.close()
    if as_json:
        payload = {
            "summary": summary.as_dict(),
            "sessions": [dict(r) for r in sessions],
            "sales": [dict(r) for r in sales],
            "loops": loops,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 0
    title = f"Essais dérivés de tes journaux : {system}" if system else "Essais dérivés de tes journaux"
    print(engine.render(sessions, sales, summary, title=title))
    if loops:
        print("\nBoucles de minage, les plus récentes d'abord")
        print("\n".join(mining_loops.render_lines(loops)))
    return 0


def _methods(settings: Settings, text: str | None) -> frozenset[str]:
    from emerit.rules import parse_methods

    return parse_methods(text, settings.mining_methods) if text else settings.mining_methods


def cmd_sheet(settings: Settings, name: str, as_json: bool, methods: str | None = None) -> int:
    from datetime import UTC, datetime

    from emerit import candidates as engine
    from emerit import market_selection, sheet
    from emerit import trials as trial_engine

    conn = _open_database(settings)
    try:
        rules = _rules(settings)
        trial_engine.ensure_derived(conn, settings, rules)
        address = _resolve_address(settings, conn, name)
        if address is None:
            print(f"système inconnu : {name} (résolution Ardent impossible ou hors ligne)")
            return 1
        now = datetime.now(UTC)
        selection = market_selection.load(conn)
        candidate = engine.evaluate_one(
            conn,
            address,
            name,
            settings,
            rules,
            now=now,
            methods=_methods(settings, methods),
            selection=selection,
        )
        data = sheet.build(conn, candidate, now, settings=settings, rules=rules, selection=selection)
    finally:
        conn.close()
    if as_json:
        from emerit.score import project_candidate_mining_details

        data = {**data, "candidate": project_candidate_mining_details(data["candidate"])}
        print(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    print(sheet.render(data, settings, rules, now))
    return 0


def _tolerant_console() -> None:
    """Console Windows en cp1252 : remplace les caractères non encodables au lieu d'interrompre la commande."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def cmd_import_dump(
    settings: Settings,
    file: str | None,
    radius: float | None,
    url: str | None,
    center: str | None,
    delete: bool,
) -> int:
    import urllib.parse

    from emerit.candidates import _reference_position
    from emerit.sources.spansh import DEFAULT_IMPORT_RADIUS_LY, GALAXY_DUMP_URL, import_dump

    radius_ly = radius if radius and radius > 0 else DEFAULT_IMPORT_RADIUS_LY
    dump_url = url or GALAXY_DUMP_URL
    conn = _open_database(settings)
    try:
        if center:
            try:
                x, y, z = (float(part) for part in center.split(","))
            except ValueError:
                print("--center attend trois nombres séparés par des virgules")
                return 2
            reference: tuple[float, float, float] | None = (x, y, z)
        else:
            reference = _reference_position(conn, settings.reference_system)
        if reference is None:
            print(
                f"coordonnées de {settings.reference_system} inconnues : lance `emerit markets` d'abord"
                " ou donne --center x,y,z"
            )
            return 1
        if file:
            path = Path(file)
            if not path.is_file():
                print(f"fichier introuvable : {path}")
                return 1
        else:
            if settings.offline_mode:
                print("mode hors ligne : donne --file pour importer un dump déjà téléchargé")
                return EXIT_OFFLINE
            path = settings.data_dir / (Path(urllib.parse.urlsplit(dump_url).path).name or "galaxy_dump.json.gz")
            client = _client(settings, conn)
            last = [0]

            def on_download(done: int, total: int | None) -> None:
                if done - last[0] >= 200 * 1024 * 1024 or (total is not None and done >= total):
                    last[0] = done
                    text = f"  téléchargé {done / 1e9:.2f} Go" + (f" / {total / 1e9:.2f} Go" if total else "")
                    print(text, flush=True)

            print(f"téléchargement de {dump_url} vers {path} (reprise possible)")
            size = client.download(dump_url, path, progress=on_download)
            print(f"fichier complet : {size / 1e9:.2f} Go")
        print(f"import des systèmes à moins de {radius_ly:g} AL de {settings.reference_system} depuis {path.name}")

        def on_progress(report: Any) -> None:
            print(f"  {report.seen} systèmes lus, {report.kept} retenus", flush=True)

        report = import_dump(conn, settings, path, reference=reference, radius_ly=radius_ly, progress=on_progress)
        print(
            f"import terminé : {report.kept} systèmes retenus sur {report.seen} lus"
            f" ({report.skipped_far} hors rayon, {report.skipped_invalid} sans coordonnées),"
            f" {report.ops} enregistrements. Relance `emerit candidates` ou « Recalculer les destinations »"
            " (écran Collecte)."
        )
        if delete and not file:
            path.unlink(missing_ok=True)
            print("fichier supprimé")
    finally:
        conn.close()
    return 0


def cmd_import_factions(settings: Settings, file: str | None) -> int:
    """Faction de chaque station et états des factions, relus du dump galactique déjà téléchargé."""
    from emerit.sources.spansh import GALAXY_DUMP_NAME, import_dump_factions

    path = Path(file) if file else settings.data_dir / GALAXY_DUMP_NAME
    if not path.is_file():
        print(f"fichier introuvable : {path} (télécharge-le avec `emerit import-dump`)")
        return 1
    conn = _open_database(settings)
    try:

        def on_progress(report: Any) -> None:
            print(f"  {report.seen} systèmes lus, {report.kept} relus", flush=True)

        report = import_dump_factions(conn, path, progress=on_progress)
    finally:
        conn.close()
    print(f"factions relues pour {report.kept} systèmes sur {report.seen} lus dans {path.name}")
    return 0


def cmd_penalties(
    settings: Settings, name: str, ssp: str | None, bfp: str | None, note: str | None, clear: bool
) -> int:
    from datetime import UTC, datetime

    from emerit import terms
    from emerit.powerplay import cycle_id, iso_utc
    from emerit.rules import normalize_penalty
    from emerit.storage import repo

    levels = {}
    for kind, raw in (("ssp", ssp), ("bfp", bfp)):
        if raw is None or clear:
            levels[kind] = None
            continue
        level = normalize_penalty(raw)
        if level is None:
            print(f"niveau {kind.upper()} inconnu : {raw} (attendu standard, moderate, high, very high)")
            return 2
        levels[kind] = level
    if not clear and levels["ssp"] is None and levels["bfp"] is None:
        print("rien à mémoriser : donner --ssp et/ou --bfp, ou --clear")
        return 2
    conn = _open_database(settings)
    try:
        address = _resolve_address(settings, conn, name)
        if address is None:
            print(f"système inconnu : {name}")
            return 1
        moment = datetime.now(UTC)
        conn.execute("BEGIN IMMEDIATE")
        try:
            repo.set_system_penalties(
                conn, address, name, levels["ssp"], levels["bfp"], cycle_id(moment), iso_utc(moment), note
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    if clear:
        print(f"pénalités effacées pour {name}")
    else:
        print(
            # les termes du terminal : ceux du réglage « Termes du jeu », à défaut le français (`main`)
            f"pénalités mémorisées pour {name} : SSP {terms.term('penalty_level', levels['ssp'])}"
            f" / BFP {terms.term('penalty_level', levels['bfp'])} (cycle {cycle_id(moment)})"
        )
    return 0


def cmd_history(
    settings: Settings,
    action: str,
    power: str | None = None,
    yes: bool = False,
    ask: Callable[[str], str] = input,
    *,
    now: datetime | None = None,
) -> int:
    """Historique des factions : état, rattrapage, et puissances suivies en plus de la tienne (sur confirmation)."""
    from emerit import archive_zones, history
    from emerit.storage import repo

    rules = _rules(settings)
    fixed_time = now

    def clock():
        return fixed_time or datetime.now(UTC)

    now = clock()
    conn = _open_database(settings)

    def extras():
        return _zone_extras(conn)

    try:
        if action == "track" and power:
            try:
                size = history.track(conn, power, settings, rules, now, confirmed=yes, extra=extras)
            except history.ConfirmationRequired as exc:
                answer = ask(f"{exc}. Continuer ? [o/N] ").strip().lower()
                if answer not in ("o", "oui", "y", "yes"):
                    print("rien n'a été téléchargé")
                    return 0
                size = history.track(conn, power, settings, rules, now, confirmed=True, extra=extras)
            print(f"zone suivie : {size} systèmes ; `emerit history catch-up` rattrape ses journées d'archive")
            return 0
        if action == "untrack" and power:
            history.untrack(conn, power, settings, now)
            print(f"{power} n'est plus suivie ; son historique reste en place")
            return 0
        if action == "catch-up":
            history.ensure_selected(conn, settings, now)
            # la zone de ta puissance garde ce que la tâche de l'application y met : sans eux, la commande retirait de
            # l'historique les systèmes des factions suivies et tes cibles jusqu'au passage suivant de la tâche
            for row in repo.tracked_powers(conn):
                power = str(row["power"])
                size, _added = history.update_zone(
                    conn,
                    power,
                    rules,
                    now,
                    extra=extras if power == settings.power else (),
                    archive_days=settings.archive_days,
                )
                print(f"zone de {power} : {size} systèmes")
            if settings.offline_mode:
                print("mode hors ligne : pas de rattrapage")
                return EXIT_OFFLINE
            with ExitStack() as active:
                paced = None
                try:
                    client, attempt = active.enter_context(_cli_collection(settings, conn, "history", clock=clock))
                except collection_pass.CollectionPaced as exc:
                    client = attempt = None
                    paced = exc
                report = history.catch_up(conn, client, settings, today=now.astimezone(UTC).date())
                summary = report.summary()
                print(summary)
                if attempt is not None:
                    attempt.summary = summary
                elif report.pending_days or not (report.days or report.local_files):
                    return _collection_wait("history", paced)
            return 0
        for row in history.status(conn):
            state = "suivie" if row["active"] else "plus suivie"
            origin = "d'office" if row["origin"] == "selected" else "sur confirmation"
            print(
                f"{row['power']} : {state} ({origin}), zone de {row['zone_systems'] or 0} systèmes,"
                f" {row['archive_days']} journée(s) d'archive rejouée(s), la dernière le {row['last_day'] or '-'}"
            )
        return 0
    except archive_zones.ZoneChanged:
        print("La zone suivie a changé pendant le calcul. Elle sera revérifiée au prochain passage.")
        return EXIT_PACED
    finally:
        conn.close()


def cmd_strategy(
    settings: Settings,
    action: str | None,
    name: str | None = None,
    *,
    limit: int = 5,
    window: int | None = None,
    radius: float | None = None,
    faction: str | None = None,
    as_json: bool = False,
    track: bool = False,
    yes: bool = False,
    ask: Callable[[str], str] = input,
    now: datetime | None = None,
) -> int:
    """Onglet Stratégie dans le terminal : tableau de bord, fiche d'un système, cibles (décision D150). `now` :
    l'instant du calcul (l'horloge, sinon ; les tests le fixent)."""
    from emerit import archive_zones, sheet, strategy
    from emerit.app.views import resolve_local
    from emerit.powerplay import canonical_power, iso_utc
    from emerit.storage import repo

    rules = _rules(settings)
    now = now or datetime.now(UTC)
    conn = _open_database(settings)
    try:
        # ton point de départ, celui de la fenêtre : le système choisi, sinon ta dernière position, sinon le profil
        reference = _departure(conn, settings, rules, now)[0]
        action = {"pin": "squad", "unpin": "drop"}.get(action or "", action)
        if action in ("squad", "perso", "drop", "show"):
            found = resolve_local(conn, name or "")
            if found is None:
                print(f"système inconnu localement : {name}")
                return 3
            address, label = found
            if action == "show":
                prefs = strategy.load_prefs(
                    conn, rules, settings.power, reference, faction=faction, window_hours=window
                )
                view = strategy.build(conn, rules, prefs, now)
                data = strategy.detail(conn, rules, prefs, address, now, view=view)
                if data is None:
                    print(f"{label} : aucune donnée")
                    return 3
                if as_json:
                    shown = {key: value for key, value in data.items() if key != "document"}
                    print(json.dumps(shown, ensure_ascii=False, indent=2, default=str))
                else:
                    print(sheet.render_text(data["document"], heading="STRATÉGIE"))
                return 0
            conn.execute("BEGIN IMMEDIATE")
            if action == "drop":
                for kind in repo.SYSTEM_TARGET_KINDS:
                    repo.set_strategy_target(conn, kind, str(address), label, iso_utc(now), active=False)
            else:
                repo.set_strategy_target(conn, action, str(address), label, iso_utc(now), system_address=address)
            archive_zones.request_check(conn, archive_zones.SYSTEM_TARGET, now)
            conn.execute("COMMIT")
            said = {"squad": "cible d'escadron", "perso": "cible perso", "drop": "retiré des cibles"}[action]
            print(f"{label} : {said}")
            return 0
        if action in ("target", "untarget"):
            power = str(canonical_power(name) or name or "").strip()
            if power not in rules.headquarters:
                print(f"puissance inconnue : {name}")
                return 3
            if power == settings.power and action == "target":
                print("ta propre puissance ne se cible pas")
                return 3
            follow = False
            if action == "target" and track:
                question = (
                    f"Suivre l'historique de la zone de {power} rejoue {settings.archive_days} journées d'archive EDDN."
                    " Continuer ? [o/N] "
                )
                answer = "o" if yes else ask(question)
                follow = answer.strip().lower() in ("o", "oui", "y", "yes")
            conn.execute("BEGIN IMMEDIATE")
            repo.set_strategy_target(conn, "power", power, power, iso_utc(now), active=action == "target")
            if follow:
                repo.set_tracked_power(conn, power, "confirmed", True, iso_utc(now))
                archive_zones.request_check(conn, archive_zones.TRACKED_POWER, now)
            conn.execute("COMMIT")
            print(f"{power} {'ciblée' if action == 'target' else 'plus ciblée'}")
            if follow:
                print("zone suivie : `emerit history catch-up` rattrape ses journées d'archive")
            return 0
        prefs = strategy.load_prefs(
            conn, rules, settings.power, reference, faction=faction, radius_ly=radius, window_hours=window
        )
        view = strategy.build(conn, rules, prefs, now)
        if as_json:
            print(json.dumps(view, ensure_ascii=False, indent=2, default=str))
        else:
            print(strategy.text_report(view, limit=limit or None))
        return 0
    finally:
        conn.close()


def cmd_share(
    settings: Settings,
    what: str,
    name: str | None = None,
    card_kind: str | None = None,
    *,
    period: str | None = None,
    targets_only: bool = False,
    part: str | None = None,
    dry_run: bool = False,
    yes: bool = False,
    ask: Callable[[str], str] = input,
    now: datetime | None = None,
    language: str | None = None,
) -> int:
    """Partage sur Discord une synthèse de l'écran Stratégie ou la carte d'un système (décision D153) : le webhook est
    celui saisi dans l'écran Réglages ; `--dry-run` montre le message, et rien ne part sans confirmation.

    `alerts` et `report` (D154) montrent seulement ce que l'application enverrait maintenant : les alertes en attente
    (comme si elles étaient cochées) et le rapport de la semaine ; c'est l'application qui les envoie. Eux et les
    synthèses `powerplay`, `bgs` se calculent sur le périmètre des réglages Discord (décision 8), ton point de départ
    étant celui de la fenêtre (`profile.departure`, ta position lue dans tes journaux en base) : l'aperçu est celui de
    la fenêtre. `activity` (D159) : ton rapport personnel sur `period` (par défaut la période du bilan, celle de
    l'écran Bilan, à défaut depuis le tick), complet ou des seules cibles d'escadron (`targets_only`), pour le webhook
    Bilan. Le message est dans la langue du salon (C3), ou `language` (`--lang fr|en`)."""
    from dataclasses import replace

    from emerit import alerts, i18n, share, strategy
    from emerit.app import present
    from emerit.app.views import resolve_local
    from emerit.powerplay import iso_utc
    from emerit.storage import repo

    if part is not None and (what != "activity" or part not in share.PERSONAL_KINDS):
        print("--part attend activity et powerplay ou bgs")
        return 2
    rules = _rules(settings)
    now = now or datetime.now(UTC)
    conn = _open_database(settings)
    confirmed_receipts: list[Any] = []

    def lang_of(kind: str) -> i18n.Lang:
        """La langue du message : `--lang`, sinon celle du salon (C3), sinon celle de l'interface enregistrée."""
        return share.channel_lang(kind, language or alerts.webhook_language(conn, kind))

    try:
        # ton point de départ, calculé comme dans la fenêtre : le système choisi, sinon le dernier de tes journaux
        departure = _departure(conn, settings, rules, now)
        prefs = strategy.load_prefs(conn, rules, settings.power, departure[0])
        if what in ("alerts", "report") or what in share.KINDS:
            config = alerts.read_settings(conn, windows=rules.strategy.windows_hours)
            scope = alerts.discord_scope(conn, rules, settings.power, config, departure=departure)
        if what in ("alerts", "report"):
            if what == "report" and name not in share.KINDS:
                print("rapport de quel webhook ? emerit share report powerplay|bgs")
                return 2
            for kind in [str(name)] if what == "report" else list(share.KINDS):
                lang = lang_of(kind)
                label = share.kind_label(kind, lang)
                print(f"== périmètre {label} : {present.discord_scope_plain(scope.info(), kind, config)}")
                if what == "report":
                    data = alerts.preview(conn, rules, scope, config, kind, now, lang=lang)
                    print(share.to_markdown(data["report"], limit=None, lang=lang))
                    continue
                state = "cochées" if config[kind].alerts else "non cochées : voici ce qui partirait"
                shown = {**config, kind: replace(config[kind], alerts=True)}
                data = alerts.preview(conn, rules, scope, shown, kind, now, lang=lang)
                print(f"== alertes {label} ({state}) : {data['current']} en cours")
                batches = data.get("alert_batches") or ([data["alerts"]] if data["alerts"] else [])
                if batches:
                    print("\n\n---\n\n".join(share.to_markdown(batch, limit=None, lang=lang) for batch in batches))
                elif not data.get("alert_refusals"):
                    print("rien en attente")
                if data.get("alert_refusals"):
                    print(lang.tr(N_("Alertes impossibles à préparer : {0}")).format(", ".join(data["alert_refusals"])))
            return 0
        if what == "activity":
            from emerit import contribution

            # la période du bilan (écran Bilan), à défaut depuis le tick (décision 7)
            chosen_period = period or repo.get_meta(conn, "ui:squad_period")
            loaded = (contribution.load_recap if part is not None else contribution.load)(
                conn,
                rules,
                power=settings.power,
                faction=prefs.faction,
                squad=sorted(prefs.squad_systems),
                period=contribution.parse_period(chosen_period),
                now=now,
            )
            data = loaded["activity"] if part is not None else loaded
            from emerit.journal.identity import commander_name

            override = repo.get_meta(conn, share.SIGNATURE_META_KEY)
            signature = share.activity_signature(override, commander_name(settings.journal_dir))
            scope = "targets" if targets_only else "all"
            # la langue du salon Bilan (C3), à défaut celle que la fenêtre a enregistrée pour l'interface
            kind = share.personal_kind(part) if part is not None else "activity"
            lang = lang_of(kind)
            if part is None:
                payload = share.activity_report(data, lang=lang, scope=scope, signature=signature, now=now)
            else:
                snapshot = {
                    "schema_version": 1,
                    "identity": {"generation": 0, "snapshot_id": 1},
                    "facts": loaded["bgs_facts"],
                    "computed_at": iso_utc(now),
                    "report_lang": lang,
                    "signature": signature,
                }
                payload = share.personal_report(
                    data, part=part, lang=lang, scope=scope, signature=signature, now=now, bgs_snapshot=snapshot
                )
            if dry_run:
                print(share.to_markdown(payload, limit=None, lang=lang))
                return 0
            return _send_share(settings, conn, kind, payload, yes=yes, ask=ask, receipt_sink=confirmed_receipts)
        if what in share.KINDS:
            kind = what
            payload = alerts.digest_payload(conn, rules, scope, config, kind, now, lang=lang_of(kind))
            if dry_run:
                print(share.to_markdown(payload, lang=lang_of(kind)))
                return 0
            return _send_share(settings, conn, kind, payload, yes=yes, ask=ask, receipt_sink=confirmed_receipts)
        view = strategy.build(conn, rules, prefs, now)
        if what == "system":
            found = resolve_local(conn, name or "")
            if found is None:
                print(f"système inconnu localement : {name}")
                return 3
            detail = strategy.detail(conn, rules, prefs, found[0], now, view=view)
            cards = [c for c in (detail or {}).get("cards") or [] if card_kind in (None, share.card_kind(c))]
            if detail is None or not cards:
                print(f"{found[1]} : aucune carte à partager")
                return 3
            kind = share.card_kind(cards[0])
            payload = share.card_message(cards[0], detail, now, lang=lang_of(kind))
        else:
            print(f"que partager ? {what}")
            return 2
        if dry_run:
            print(share.to_markdown(payload, lang=lang_of(kind)))
            return 0
        return _send_share(settings, conn, kind, payload, yes=yes, ask=ask, receipt_sink=confirmed_receipts)
    finally:
        if confirmed_receipts:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - a local cleanup failure cannot undo a confirmed send
                pass
        else:
            conn.close()


def _send_share(
    settings: Settings,
    conn: Any,
    kind: str,
    payload: dict[str, Any],
    *,
    yes: bool,
    ask: Callable[[str], str],
    receipt_sink: list[Any] | None = None,
) -> int:
    """Publie un message sur le webhook `kind` saisi dans l'écran Réglages, après confirmation (sauf `yes`)."""
    from emerit import share, vault
    from emerit.storage import repo

    label = share.kind_label(kind, share.FRENCH)  # la ligne de commande parle français
    stored = repo.get_meta(conn, share.WEBHOOK_META_KEYS[kind])
    if not stored:
        print(f"aucun webhook {label} : renseigne-le dans l'écran Réglages de l'application")
        return 3
    try:
        url = vault.unprotect(stored)
    except ValueError as exc:
        print(f"webhook {label} illisible : {exc}")
        return 3
    if not yes and ask(f"Publier sur le webhook {label} ? [o/N] ").strip().lower() not in ("o", "oui", "y", "yes"):
        print("rien n'a été envoyé")
        return 0
    if settings.offline_mode:
        print("mode hors ligne : aucun envoi")
        return EXIT_OFFLINE
    try:
        confirmed = share.send_manual(_client(settings, conn), url, payload)
    except share.ShareError as exc:
        print(str(exc))
        return 4
    if not confirmed.message_id:
        raise RuntimeError("Invalid confirmed send receipt")
    if receipt_sink is not None:
        receipt_sink.append(confirmed)
    try:
        print(f"message publié sur le webhook {label}")
    except Exception:  # noqa: BLE001 - an output failure cannot undo a confirmed send
        pass
    return 0


def cmd_update(settings: Settings, url: str | None, download: bool) -> int:
    """La version du manifeste, comparée à celle-ci ; `--download` prend l'installeur, sans le
    lancer."""
    from emerit import automatic_update, update
    from emerit.app.jobs import NETWORK_FLOORS
    from emerit.config import DEFAULT_UPDATE_URL
    from emerit.net import HttpError
    from emerit.storage import update_checks

    if settings.offline_mode:
        print("mode hors ligne : aucune vérification")
        return EXIT_OFFLINE
    target = url or settings.update_url
    if not target:
        print("aucune adresse de mise à jour configurée (EMERIT_UPDATE_URL)")
        return 1
    conn = _open_database(settings)
    try:
        floor = NETWORK_FLOORS["update"]
        _state, wait = update_checks.admit(conn, lambda: datetime.now(UTC), floor, on_demand=download)
        if wait is not None:
            return _report_paced("update", floor, wait)
        client = _client(settings, conn)
        success = False
        try:
            release = update.read_latest(client, target)
            success = True
        except (update.UpdateError, HttpError, ValueError) as exc:
            print(str(exc))
            return 1
        finally:
            update_checks.finish(conn, datetime.now(UTC), success=success)
        if target == DEFAULT_UPDATE_URL:
            automatic_update.offered(conn, release if update.is_newer(release.version) else None)
        if not update.is_newer(release.version):
            print(f"à jour : Emerit {__version__} (publiée : {release.version})")
            return 0
        print(f"version {release.version} disponible (tu as la {__version__}) ; notes : {release.notes_url}")
        if not download:
            print(f"`emerit update --download` prend l'installeur, ou la page du projet : {release.notes_url}")
            return 0
        try:
            path = update.download(settings, release, client=client)
        except update.UpdateError as exc:
            print(str(exc))
            return 1
        print(f"installeur téléchargé et vérifié : {path} (à lancer toi-même)")
    finally:
        conn.close()
    return 0


def cmd_seed(settings: Settings, args: argparse.Namespace) -> int:
    """`emerit seed build` construit la base de départ depuis un dump ; `emerit seed fetch` l'installe (D165)."""
    from emerit import seed

    if args.action == "build":
        center = seed.DEFAULT_CENTER
        if args.center:
            try:
                x, y, z = (float(part) for part in args.center.split(","))
            except ValueError:
                print("--center attend trois nombres séparés par des virgules")
                return 2
            center = (x, y, z)
        radius = args.radius if args.radius and args.radius > 0 else seed.DEFAULT_RADIUS_LY

        def on_progress(report: Any) -> None:
            print(f"  {report.seen} systèmes lus, {report.kept} retenus", flush=True)

        try:
            manifest = seed.build(
                settings,
                Path(args.dump),
                Path(args.out),
                center=center,
                radius_ly=radius,
                progress=on_progress,
                community_db=Path(args.community_db) if args.community_db else None,
                public_archives=Path(args.public_archives) if args.public_archives else None,
            )
        except seed.SeedError as exc:
            print(str(exc))
            return 1
        print(
            f"base de départ : {manifest.systems} systèmes, {manifest.stations} stations, {manifest.markets} marchés,"
            f" {manifest.size / 1e6:.0f} Mo ({manifest.size_gz / 1e6:.0f} Mo compressés), schéma"
            f" {manifest.schema_version} -> {Path(args.out) / manifest.file}"
        )
        return 0
    if args.action == "install":
        try:
            built = seed.install_file(settings, Path(args.file), force=args.force)
        except seed.SeedError as exc:
            print(str(exc))
            return 1
        print(
            "base de départ installée"
            + (f" (construite le {built[:10]})" if built else "")
            + " ; migrations appliquées"
        )
        return 0
    if settings.offline_mode:
        print("mode hors ligne : aucun téléchargement")
        return EXIT_OFFLINE
    last = [0]

    def on_step(step: str, done: int, total: int | None) -> None:
        if done - last[0] >= 50 * 1024 * 1024 or (total is not None and done >= total):
            last[0] = done
            label = "téléchargé" if step == "download" else "installé"
            print(f"  {label} {done / 1e6:.0f} Mo" + (f" / {total / 1e6:.0f} Mo" if total else ""), flush=True)

    try:
        manifest = seed.fetch(settings, args.url or settings.seed_url, progress=on_step, force=args.force)
    except seed.SeedError as exc:
        print(str(exc))
        return 1
    print(f"base de départ installée : {manifest.systems} systèmes, construite le {manifest.built_at[:10]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    from emerit.storage.db import MigrationBusy

    try:
        return _dispatch(argv)
    except MigrationBusy as exc:
        print(str(exc))
        return 4


def _dispatch(argv: list[str] | None) -> int:
    _tolerant_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = settings_from_args(args)
        if args.command == "ui":
            try:
                from emerit.app.qt import run_ui
            except ImportError as exc:
                print(f"interface indisponible ({exc}) : installer PySide6, par exemple `pip install -e .[ui]`")
                return 5

            def prepare_session(effective: Settings) -> Settings:
                profiled = complete_profile(effective)
                configure_logging(profiled.log_level, profiled.log_dir)
                install_terms(profiled)
                return profiled

            return run_ui(
                settings,
                enable_eddn=not args.no_eddn,
                enable_journal=not args.no_journal,
                smoke=args.smoke,
                chosen_journal_dir=args.journal_dir is None,
                prepare_session=prepare_session,
            )
        from emerit import startup_preferences

        settings = startup_preferences.for_launch(settings)
    except ConfigError as exc:
        parser.error(str(exc))
        return 2
    settings = complete_profile(settings)
    if args.command in NEEDS_POWER and not settings.power:
        print(
            "aucune puissance connue : renseigne EMERIT_POWER, choisis-la dans l'application (écran Destinations),"
            " ou lance le jeu engagé auprès d'une puissance pour qu'Emerit la lise dans tes journaux"
        )
        return 2
    if args.command == "config":
        for key, value in settings.describe().items():
            print(f"{key} = {value}")
        return 0
    if args.command == "status":
        return cmd_status(settings)
    configure_logging(settings.log_level, settings.log_dir)
    install_terms(settings)
    from emerit import collector

    if args.command == "collect":
        return collector.run_collector(
            settings,
            duration=args.duration,
            enable_eddn=not args.no_eddn,
            enable_journal=not args.no_journal,
        )
    if args.command == "backfill":
        return collector.run_rescan(settings) if args.rescan else collector.run_backfill(settings)
    if args.command == "snapshot-market":
        return collector.run_market_snapshot(settings)
    if args.command == "prune":
        return cmd_prune(settings, args.market_days, args.vacuum)
    if args.command == "sites":
        return cmd_sites(settings, not args.no_resolve)
    if args.command == "markets":
        return cmd_markets(settings, args.max_days, args.commodities)
    if args.command == "powerplay-refresh":
        return cmd_powerplay_refresh(settings, args.max, args.max_age_hours)
    if args.command == "enrich":
        return cmd_enrich(settings, args.systems)
    if args.command == "candidates":
        return cmd_candidates(
            settings, args.top, args.json, not args.no_store, args.commodities, args.enrich, args.methods
        )
    if args.command == "trials":
        return cmd_trials(settings, args.system, args.limit, args.json, args.rebuild)
    if args.command == "sheet":
        return cmd_sheet(settings, " ".join(args.system), args.json, args.methods)
    if args.command == "import-dump":
        if args.factions_only:
            return cmd_import_factions(settings, args.file)
        return cmd_import_dump(settings, args.file, args.radius, args.url, args.center, args.delete)
    if args.command == "penalties":
        return cmd_penalties(settings, " ".join(args.system), args.ssp, args.bfp, args.note, args.clear)
    if args.command == "history":
        power = " ".join(args.power) if getattr(args, "power", None) else None
        return cmd_history(settings, args.action, power, getattr(args, "yes", False))
    if args.command == "strategy":
        name = " ".join(args.name) if getattr(args, "name", None) else None
        return cmd_strategy(
            settings,
            args.action,
            name,
            limit=args.limit,
            window=args.window,
            radius=args.radius,
            faction=args.faction,
            as_json=args.json,
            track=getattr(args, "track", False),
            yes=getattr(args, "yes", False),
        )
    if args.command == "share":
        return cmd_share(
            settings,
            args.what,
            " ".join(args.name) or None,
            args.card,
            period=args.period,
            targets_only=args.targets,
            part=args.part,
            dry_run=args.dry_run,
            yes=args.yes,
            language=args.lang,
        )
    if args.command == "seed":
        return cmd_seed(settings, args)
    if args.command == "update":
        return cmd_update(settings, args.url, args.download)
    parser.error("commande inconnue")
    return 2
