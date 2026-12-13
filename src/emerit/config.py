# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Configuration d'Emerit.

Sources, par précédence décroissante : surcharges explicites (ligne de commande), variables
d'environnement `EMERIT_*`, fichier `.env` optionnel, valeurs par défaut. Le fichier `.env` n'est lu
que si un chemin lui est explicitement passé : les tests et diagnostics n'en fournissent jamais.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path

from emerit import SOURCE_URL
from emerit.catalog import MINEABLE_COMMODITIES, PAD_RANK, STRONGHOLD_CARRIER_NAMES, commodity_symbol
from emerit.powerplay import canonical_power
from emerit.rules import parse_methods

ENV_PREFIX = "EMERIT_"
DEFAULT_EDDN_RELAY = "tcp://eddn.edcd.io:9500"
_TRUE = {"1", "true", "yes", "on", "oui"}
_FALSE = {"0", "false", "no", "off", "non", ""}


class ConfigError(ValueError):
    """Configuration invalide."""


# base de départ publiée avec Emerit (décision D165) : vide tant que le dépôt n'est pas publié
# manifeste de la base de départ servie par la page du projet (décision D169) ; `seed.sqlite3.gz` est à côté
DEFAULT_SEED_URL = "https://allira.space/emerit/seed/seed.json"
DEFAULT_UPDATE_URL = f"{SOURCE_URL}/releases/latest/download/latest.json"
ENRICH_MAX_PER_RUN = 20
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def default_journal_dir() -> Path:
    return Path.home() / "Saved Games" / "Frontier Developments" / "Elite Dangerous"


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "Emerit"


@dataclass(frozen=True, slots=True)
class Settings:
    journal_dir: Path
    data_dir: Path
    offline_mode: bool = False
    log_level: str = "INFO"
    eddn_enabled: bool = True
    eddn_relay: str = DEFAULT_EDDN_RELAY
    eddn_max_age_hours: float = 24.0
    eddn_future_tolerance_seconds: float = 300.0
    eddn_idle_reconnect_seconds: float = 300.0
    bubble_radius_ly: float = 1000.0
    commodity_watchlist: frozenset[str] | None = MINEABLE_COMMODITIES
    keep_carrier_markets: bool = False
    market_history_days: int = 60
    pp_sample_interval_minutes: int = 60
    # historique des factions : journées d'archive EDDN rattrapées, et ancienneté conservée (jours) ; trente
    # journées, pour situer l'heure du tick BGS de chaque système (D156)
    archive_days: int = 30
    history_retention_days: int = 30
    journal_backfill: bool = True
    journal_poll_seconds: float = 2.0
    stronghold_carrier_names: tuple[str, ...] = STRONGHOLD_CARRIER_NAMES
    # profil et recherche de candidats (phase B)
    power: str = ""  # vide : choisie dans la fenêtre, sinon lue dans les journaux (`emerit.profile`)
    required_pad: str = "M"
    mining_methods: frozenset[str] = frozenset({"laser"})
    reference_system: str = ""  # vide : le siège de la puissance (`emerit.profile.default_reference`)
    # manifeste de la base de départ (`emerit.seed`) ; vide : rien n'est proposé au premier lancement
    seed_url: str = ""
    # Check daily. Installed Windows copies can apply a verified release on the next normal launch.
    update_check: bool = True
    update_install: bool = True
    update_url: str = ""
    market_radius_ly: float = 500.0
    # Trading freshness window, and the age beyond which a mineral quote is uncertain or too old to inform a peer.
    market_max_age_hours: float = 720.0
    # Younger direct readings are shown as recent. Older ones remain available for verification.
    market_fresh_hours: float = 72.0
    min_demand: int = 500
    http_min_interval_seconds: float = 0.25
    rules_file: Path | None = None
    # application : tâches automatiques (phase D)
    jobs_enabled: bool = True
    candidates_interval_minutes: float = 30.0
    markets_interval_hours: float = 6.0
    powerplay_interval_hours: float = 12.0
    sites_interval_days: float = 7.0
    enrich_per_run: int = 5
    locked_startup_options: frozenset[str] = field(default_factory=frozenset, repr=False)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "emerit.sqlite3"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def describe(self) -> dict[str, str]:
        """Représentation lisible, sans secret (il n'y en a aucun dans cette configuration)."""
        out: dict[str, str] = {}
        for item in fields(self):
            if item.name == "locked_startup_options":
                continue
            value = getattr(self, item.name)
            if isinstance(value, frozenset):
                text = ", ".join(sorted(value))
            elif value is None:
                text = "(toutes)" if item.name == "commodity_watchlist" else "(aucune)"
            elif isinstance(value, tuple):
                text = " | ".join(value)
            else:
                text = str(value)
            out[item.name] = text
        out["db_path"] = str(self.db_path)
        return out


def parse_env_file(path: Path) -> dict[str, str]:
    """Lit un fichier `.env` minimal : `CLE=VALEUR`, commentaires `#`, guillemets simples ou doubles."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key.startswith(ENV_PREFIX):
            values[key] = value
    return values


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    lowered = value.strip().lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"valeur booléenne invalide : {value!r}")


def _as_float(value: str | None, default: float, name: str) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} : nombre attendu, reçu {value!r}") from exc


def _as_int(value: str | None, default: int, name: str) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} : entier attendu, reçu {value!r}") from exc


def parse_watchlist(value: str | None) -> frozenset[str] | None:
    if value is None or value.strip() == "":
        return MINEABLE_COMMODITIES
    if value.strip().lower() in ("*", "all", "toutes"):
        return None
    symbols = {commodity_symbol(part) for part in value.split(",") if part.strip()}
    if not symbols:
        return MINEABLE_COMMODITIES
    return frozenset(symbols)


def _parse_carrier_names(value: str | None) -> tuple[str, ...]:
    if value is None or value.strip() == "":
        return STRONGHOLD_CARRIER_NAMES
    names = tuple(part.strip() for part in value.split("|") if part.strip())
    return names or STRONGHOLD_CARRIER_NAMES


def _parse_pad(value: str | None) -> str:
    if value is None or value.strip() == "":
        return "M"
    text = value.strip().upper()
    aliases = {
        "S": "S",
        "SMALL": "S",
        "PETIT": "S",
        "1": "S",
        "M": "M",
        "MEDIUM": "M",
        "MOYEN": "M",
        "2": "M",
        "L": "L",
        "LARGE": "L",
        "GRAND": "L",
        "3": "L",
    }
    if text not in aliases:
        raise ConfigError(f"EMERIT_REQUIRED_PAD invalide : {value!r} (attendu S, M ou L)")
    pad = aliases[text]
    assert pad in PAD_RANK
    return pad


def _parse_methods(value: str | None) -> frozenset[str]:
    try:
        return parse_methods(value)
    except ValueError as exc:
        raise ConfigError(f"EMERIT_MINING_METHODS : {exc}") from exc


def _is_inside(child: Path, parent: Path) -> bool:
    child_abs = Path(os.path.abspath(child))
    parent_abs = Path(os.path.abspath(parent))
    return child_abs == parent_abs or parent_abs in child_abs.parents


def holds_data_dir(journal_dir: Path, data_dir: Path) -> bool:
    """Le dossier des données serait-il dans ce dossier de journaux (ou le même) ? Emerit n'écrit jamais dans le
    dossier du jeu : un tel dossier de journaux est refusé, à la configuration comme au choix fait dans la fenêtre."""
    return _is_inside(data_dir, journal_dir)


def _seed_url(raw: str | None) -> str:
    """Manifeste de la base de départ : la valeur réglée, sinon celle publiée ; `none`, `off`, `no`, `false` ou `0` :
    aucune proposée."""
    value = (raw or "").strip()
    if value.lower() in ("none", "off", "no", "false", "0"):
        return ""
    return value or DEFAULT_SEED_URL


def load_settings(
    env_file: Path | None = None,
    overrides: Mapping[str, str | None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Construit la configuration. `env_file=None` signifie : ne lire aucun fichier `.env`."""
    layers: dict[str, str] = {}
    if env_file is not None and env_file.is_file():
        layers.update(parse_env_file(env_file))
    source = environ if environ is not None else os.environ
    layers.update({key: value for key, value in source.items() if key.startswith(ENV_PREFIX)})
    if overrides:
        layers.update({key: value for key, value in overrides.items() if value is not None})

    def get(name: str) -> str | None:
        value = layers.get(ENV_PREFIX + name)
        return value if value is not None and value.strip() != "" else None

    journal_dir = Path(get("JOURNAL_DIR") or default_journal_dir()).expanduser()
    data_dir = Path(get("DATA_DIR") or default_data_dir()).expanduser()
    if _is_inside(data_dir, journal_dir):
        raise ConfigError("EMERIT_DATA_DIR ne doit jamais se trouver dans le dossier des journaux du jeu")

    log_level = (get("LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"EMERIT_LOG_LEVEL invalide : {log_level}")

    return Settings(
        journal_dir=journal_dir,
        data_dir=data_dir,
        offline_mode=_as_bool(get("OFFLINE_MODE"), False),
        log_level=log_level,
        eddn_enabled=_as_bool(get("EDDN_ENABLED"), True),
        eddn_relay=get("EDDN_RELAY") or DEFAULT_EDDN_RELAY,
        eddn_max_age_hours=_as_float(get("EDDN_MAX_AGE_HOURS"), 24.0, "EMERIT_EDDN_MAX_AGE_HOURS"),
        eddn_future_tolerance_seconds=_as_float(
            get("EDDN_FUTURE_TOLERANCE_SECONDS"), 300.0, "EMERIT_EDDN_FUTURE_TOLERANCE_SECONDS"
        ),
        eddn_idle_reconnect_seconds=_as_float(
            get("EDDN_IDLE_RECONNECT_SECONDS"), 300.0, "EMERIT_EDDN_IDLE_RECONNECT_SECONDS"
        ),
        bubble_radius_ly=_as_float(get("BUBBLE_RADIUS_LY"), 1000.0, "EMERIT_BUBBLE_RADIUS_LY"),
        commodity_watchlist=parse_watchlist(get("COMMODITY_WATCHLIST")),
        keep_carrier_markets=_as_bool(get("KEEP_CARRIER_MARKETS"), False),
        market_history_days=_as_int(get("MARKET_HISTORY_DAYS"), 60, "EMERIT_MARKET_HISTORY_DAYS"),
        pp_sample_interval_minutes=_as_int(get("PP_SAMPLE_INTERVAL_MINUTES"), 60, "EMERIT_PP_SAMPLE_INTERVAL_MINUTES"),
        archive_days=_as_int(get("ARCHIVE_DAYS"), 30, "EMERIT_ARCHIVE_DAYS"),
        history_retention_days=_as_int(get("HISTORY_RETENTION_DAYS"), 30, "EMERIT_HISTORY_RETENTION_DAYS"),
        journal_backfill=_as_bool(get("JOURNAL_BACKFILL"), True),
        journal_poll_seconds=_as_float(get("JOURNAL_POLL_SECONDS"), 2.0, "EMERIT_JOURNAL_POLL_SECONDS"),
        stronghold_carrier_names=_parse_carrier_names(get("STRONGHOLD_CARRIER_NAMES")),
        power=canonical_power(get("POWER")) or "",
        required_pad=_parse_pad(get("REQUIRED_PAD")),
        mining_methods=_parse_methods(get("MINING_METHODS")),
        reference_system=get("REFERENCE_SYSTEM") or "",
        seed_url=_seed_url(get("SEED_URL")),
        update_check=_as_bool(get("UPDATE_CHECK"), True),
        update_install=_as_bool(get("UPDATE_INSTALL"), True),
        update_url=get("UPDATE_URL") or DEFAULT_UPDATE_URL,
        market_radius_ly=_as_float(get("MARKET_RADIUS_LY"), 500.0, "EMERIT_MARKET_RADIUS_LY"),
        market_max_age_hours=_as_float(get("MARKET_MAX_AGE_HOURS"), 720.0, "EMERIT_MARKET_MAX_AGE_HOURS"),
        market_fresh_hours=_as_float(get("MARKET_FRESH_HOURS"), 72.0, "EMERIT_MARKET_FRESH_HOURS"),
        min_demand=_as_int(get("MIN_DEMAND"), 500, "EMERIT_MIN_DEMAND"),
        http_min_interval_seconds=_as_float(get("HTTP_MIN_INTERVAL_SECONDS"), 0.25, "EMERIT_HTTP_MIN_INTERVAL_SECONDS"),
        rules_file=Path(get("RULES_FILE")).expanduser() if get("RULES_FILE") else None,
        jobs_enabled=_as_bool(get("JOBS_ENABLED"), True),
        candidates_interval_minutes=_as_float(
            get("CANDIDATES_INTERVAL_MINUTES"), 30.0, "EMERIT_CANDIDATES_INTERVAL_MINUTES"
        ),
        markets_interval_hours=_as_float(get("MARKETS_INTERVAL_HOURS"), 6.0, "EMERIT_MARKETS_INTERVAL_HOURS"),
        powerplay_interval_hours=_as_float(get("POWERPLAY_INTERVAL_HOURS"), 12.0, "EMERIT_POWERPLAY_INTERVAL_HOURS"),
        sites_interval_days=_as_float(get("SITES_INTERVAL_DAYS"), 7.0, "EMERIT_SITES_INTERVAL_DAYS"),
        enrich_per_run=_as_int(get("ENRICH_PER_RUN"), 5, "EMERIT_ENRICH_PER_RUN"),
        locked_startup_options=frozenset(item.name for item in fields(Settings) if get(item.name.upper()) is not None),
    )
