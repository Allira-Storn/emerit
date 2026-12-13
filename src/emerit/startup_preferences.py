# SPDX-License-Identifier: GPL-3.0-or-later
"""Editable preferences for the next launch, stored with the player's other local choices."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from typing import Literal

from emerit.app.jobs import NETWORK_FLOORS
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.config import ENRICH_MAX_PER_RUN, LOG_LEVELS, ConfigError, Settings, parse_watchlist
from emerit.storage import db, repo, usage

type Value = bool | int | float | str
META_PREFIX = "ui:startup:"
log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Option:
    kind: Literal["bool", "int", "float", "choice", "text"]
    minimum: int | float = 0
    maximum: int | float = 0
    choices: tuple[str, ...] = ()


OPTIONS: dict[str, Option] = {
    **{
        key: Option("bool")
        for key in (
            "offline_mode",
            "eddn_enabled",
            "update_check",
            "update_install",
            "jobs_enabled",
            "keep_carrier_markets",
            "journal_backfill",
        )
    },
    "log_level": Option("choice", choices=LOG_LEVELS),
    "commodity_watchlist": Option("text"),
    "journal_poll_seconds": Option("float", 0.1, 3600),
    "eddn_max_age_hours": Option("float", 0, 8760),
    "eddn_future_tolerance_seconds": Option("float", 0, 86400),
    "eddn_idle_reconnect_seconds": Option("float", 1, 86400),
    "bubble_radius_ly": Option("float", 1, 100000),
    "market_radius_ly": Option("float", 1, 500),
    "market_max_age_hours": Option("float", 0, 87600),
    "market_fresh_hours": Option("float", 0, 87600),
    "min_demand": Option("int", 0, 2_147_483_647),
    "http_min_interval_seconds": Option("float", 0.25, 3600),
    "candidates_interval_minutes": Option("float", 1, 525600),
    "markets_interval_hours": Option("float", NETWORK_FLOORS["markets"].total_seconds() / 3600, 8760),
    "powerplay_interval_hours": Option("float", NETWORK_FLOORS["powerplay"].total_seconds() / 3600, 8760),
    "sites_interval_days": Option("float", NETWORK_FLOORS["sites"].total_seconds() / 86400, 365),
    "enrich_per_run": Option("int", 0, ENRICH_MAX_PER_RUN),
    "market_history_days": Option("int", 1, 3650),
    "pp_sample_interval_minutes": Option("int", 1, 525600),
    "archive_days": Option("int", 0, 365),
    "history_retention_days": Option("int", 1, 3650),
}


def _watchlist_text(symbols: frozenset[str] | None) -> str:
    if symbols is None:
        return "*"
    return "" if symbols == MINEABLE_COMMODITIES else ", ".join(sorted(symbols))


def value_for(settings: Settings, key: str) -> Value:
    """Return the editable, JSON-compatible value of an effective setting."""
    if key not in OPTIONS:
        raise ValueError(f"Unknown startup preference: {key}")
    value = getattr(settings, key)
    return _watchlist_text(value) if key == "commodity_watchlist" else value


def _normalize(key: str, value: object) -> Value:
    option = OPTIONS.get(key)
    if option is None:
        raise ValueError(f"Unknown startup preference: {key}")
    if option.kind == "bool" and type(value) is bool:
        return value
    if option.kind == "choice" and type(value) is str and value in option.choices:
        return value
    if option.kind == "text" and type(value) is str and len(value) <= 8192:
        symbols = parse_watchlist(value)
        if symbols is None or all(re.fullmatch(r"[a-z0-9_]+", item) for item in symbols):
            return _watchlist_text(symbols)
    if type(value) in (float, int) and option.minimum <= value <= option.maximum:
        if option.kind == "int" and type(value) is int:
            return value
        if option.kind == "float" and math.isfinite(value):
            return float(value)
    raise ValueError(f"Invalid value for startup preference: {key}")


_AGE_KEYS = {"market_fresh_hours", "market_max_age_hours"}


def validate(changes: Mapping[str, object], current: Mapping[str, Value]) -> dict[str, Value]:
    """Normalize only edited keys, applying the price-age constraint to their prospective values."""
    normalized = {key: _normalize(key, value) for key, value in changes.items()}
    if _AGE_KEYS.intersection(normalized):
        merged = {**current, **normalized}
        if merged["market_fresh_hours"] > merged["market_max_age_hours"]:
            raise ValueError("Recent market prices must fit within the maximum market age")
    return normalized


def _read(conn: sqlite3.Connection, settings: Settings) -> dict[str, Value]:
    try:
        rows = conn.execute("SELECT key, value FROM meta WHERE key GLOB ?", (META_PREFIX + "*",)).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: meta":
            raise
        return {}  # A new database may not yet have been initialized.
    values = {}
    for stored_key, raw in rows:
        key = stored_key.removeprefix(META_PREFIX)
        if key in OPTIONS and key not in settings.locked_startup_options:
            try:
                values[key] = _normalize(key, json.loads(raw))
            except (TypeError, ValueError, RecursionError):
                if key == "offline_mode":
                    values[key] = True
                    log.warning("Unreadable offline preference; starting offline")
                elif key in ("eddn_enabled", "update_check", "update_install", "jobs_enabled"):
                    values[key] = False
                    log.warning("Unreadable startup preference %s; service disabled", key)
                else:
                    log.warning("Unreadable startup preference %s; using the launch configuration", key)
    if _AGE_KEYS.intersection(values):
        fresh = values.get("market_fresh_hours", settings.market_fresh_hours)
        oldest = values.get("market_max_age_hours", settings.market_max_age_hours)
        if fresh > oldest:
            if _AGE_KEYS.intersection(settings.locked_startup_options):
                # The launch configuration takes precedence over an incompatible stored counterpart.
                for key in _AGE_KEYS:
                    values.pop(key, None)
            else:
                values["market_fresh_hours"] = oldest
    return values


def for_launch(settings: Settings) -> Settings:
    """Apply confirmed choices before logging, the welcome dialog or any network service starts."""
    if not settings.db_path.is_file():
        return settings
    try:
        with closing(db.connect_readonly(settings.db_path)) as conn:
            changes = _read(conn, settings)
        if not changes:
            return settings
        values = validate(changes, {key: value_for(settings, key) for key in OPTIONS})
        if "commodity_watchlist" in values:
            watchlist = parse_watchlist(values.pop("commodity_watchlist"))
            return replace(settings, commodity_watchlist=watchlist, **values)
        return replace(settings, **values)
    except (OSError, sqlite3.Error, usage.UsageError) as exc:
        # A failed read must never silently turn a saved offline session into an online one.
        raise ConfigError("Cannot read saved startup preferences from the local database") from exc


def save(conn: sqlite3.Connection, settings: Settings, changes: Mapping[str, Value]) -> dict[str, Value]:
    """Write all edited values in the caller's transaction, keeping concurrent edits to other fields."""
    if not conn.in_transaction or not changes or changes.keys() & settings.locked_startup_options:
        raise ValueError("Cannot save these startup preferences")
    current = {key: value_for(settings, key) for key in OPTIONS}
    current.update(_read(conn, settings))
    values = validate(changes, current)
    for key, value in values.items():
        repo.set_meta(conn, META_PREFIX + key, json.dumps(value, allow_nan=False))
    return values
