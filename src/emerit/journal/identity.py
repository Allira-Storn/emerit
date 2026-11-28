# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ce que les journaux disent de toi, relu au moment où il sert (lecture seule) : ton nom de commandant (décision
D160) et la puissance à laquelle tu es engagé (décision D163, premier lancement sans `.env`).

Emerit ne garde pas ton nom : l'événement `Commander` n'est pas retenu et `LoadGame` perd son champ `Commander` avant
d'entrer en base (`journal.events.REDACTED_FIELDS`). Seul le rapport d'activité de l'onglet Escadron le porte, à ta
demande : il est relu ici, dans les journaux les plus récents, à chaque rapport.
"""

from __future__ import annotations

import fnmatch
import json
import math
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from emerit.observations import SQUADRON_EVENTS, SQUADRON_LEFT_EVENTS
from emerit.powerplay import canonical_power, iso_utc, parse_timestamp

JOURNAL_GLOB = "Journal.*.log"
MAX_FILES = 30  # un fichier de suite (part 2 et plus) n'a pas d'en-tête de session : on remonte aux précédents
MAX_LINES = 400  # `Commander` et `LoadGame` viennent dans les premières lignes d'une session

SQUADRON_MAX_DIRECTORY_ENTRIES = 4096
SQUADRON_MAX_READ_BYTES = 32 * 1024 * 1024
SQUADRON_MAX_LINES = 12000
SQUADRON_MAX_LINE_BYTES = 1024 * 1024
SQUADRON_MAX_NAME_CHARS = 1024


@dataclass(frozen=True, slots=True)
class SquadronObservation:
    """An attributable journal observation, without a current-membership claim."""

    state: str
    name: str | None = None
    event_at: str | None = None


class _SquadronUnavailable(ValueError):
    """A bounded observation could not receive complete, stable evidence."""


def _squadron_check(stopped: Callable[[], bool]) -> None:
    if stopped():
        raise _SquadronUnavailable


def _squadron_latest(journal_dir: Path, stopped: Callable[[], bool]) -> str:
    """Select the newest matching name before qualifying its physical type."""
    _squadron_check(stopped)
    newest = None
    with os.scandir(journal_dir) as entries:
        for count, entry in enumerate(entries, 1):
            _squadron_check(stopped)
            if count > SQUADRON_MAX_DIRECTORY_ENTRIES:
                raise _SquadronUnavailable
            if fnmatch.fnmatch(entry.name, JOURNAL_GLOB) and (
                newest is None or os.path.normcase(entry.name) > os.path.normcase(newest)
            ):
                newest = entry.name
        _squadron_check(stopped)
    _squadron_check(stopped)
    if newest is None:
        raise _SquadronUnavailable
    return newest


def _squadron_fingerprint(observed: os.stat_result) -> tuple[int, int, int, int]:
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    values = observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns
    if (
        not stat.S_ISREG(observed.st_mode)
        or getattr(observed, "st_file_attributes", 0) & reparse
        or any(type(value) is not int or value < 0 for value in values)
        or values[1] == 0
    ):
        raise _SquadronUnavailable
    return values


def _squadron_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    received = {}
    for key, value in pairs:
        if key in received:
            raise _SquadronUnavailable
        received[key] = value
    return received


def _squadron_constant(_value: str) -> None:
    raise _SquadronUnavailable


def _squadron_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise _SquadronUnavailable
    return number


def _squadron_owner(event: dict[str, object], line: str, commander: str) -> str:
    fid = event.get("FID")
    if type(fid) is not str or not fid.strip() or len(fid) > 256 or _name(line) != commander:
        raise _SquadronUnavailable
    fid.encode("utf-8", errors="strict")
    return fid


def _squadron_event(event: dict[str, object]) -> SquadronObservation:
    when = None
    if type(event.get("timestamp")) is str:
        try:
            when = iso_utc(parse_timestamp(event["timestamp"]))
        except (ValueError, OverflowError):
            pass
    if event["event"] in SQUADRON_LEFT_EVENTS:
        return SquadronObservation("ended", event_at=when)
    name = event.get("SquadronName")
    if type(name) is not str or not name.strip() or len(name) > SQUADRON_MAX_NAME_CHARS:
        raise _SquadronUnavailable
    name.encode("utf-8", errors="strict")
    return SquadronObservation("observed", name, when)


def _read_squadron(journal_dir: Path, commander: str, stopped: Callable[[], bool]) -> SquadronObservation:
    latest = _squadron_latest(journal_dir, stopped)
    path = journal_dir / latest
    _squadron_check(stopped)
    before = _squadron_fingerprint(path.stat(follow_symlinks=False))
    _squadron_check(stopped)
    if before[2] > SQUADRON_MAX_READ_BYTES:
        raise _SquadronUnavailable
    owner = None
    observation = SquadronObservation("unknown")
    with path.open("rb") as handle:
        _squadron_check(stopped)
        if _squadron_fingerprint(os.fstat(handle.fileno())) != before:
            raise _SquadronUnavailable
        _squadron_check(stopped)
        total = lines = 0
        while True:
            _squadron_check(stopped)
            raw = handle.readline(min(SQUADRON_MAX_LINE_BYTES, SQUADRON_MAX_READ_BYTES - total) + 1)
            _squadron_check(stopped)
            if not raw:
                break
            total += len(raw)
            lines += 1
            if (
                total > SQUADRON_MAX_READ_BYTES
                or lines > SQUADRON_MAX_LINES
                or len(raw) > SQUADRON_MAX_LINE_BYTES
                or not raw.endswith(b"\n")
            ):
                raise _SquadronUnavailable
            line = raw.decode("utf-8", errors="strict")
            event = json.loads(
                line,
                object_pairs_hook=_squadron_pairs,
                parse_constant=_squadron_constant,
                parse_float=_squadron_float,
            )
            if type(event) is not dict:
                raise _SquadronUnavailable
            kind = event.get("event")
            if type(kind) is not str or not kind.strip():
                raise _SquadronUnavailable
            if kind in ("NewCommander", "ClearSavedGame"):
                raise _SquadronUnavailable
            if kind in ("Commander", "LoadGame"):
                received_owner = _squadron_owner(event, line, commander)
                if owner is not None and received_owner != owner:
                    raise _SquadronUnavailable
                owner = received_owner
            elif kind in SQUADRON_EVENTS:
                if owner is None:
                    raise _SquadronUnavailable
                observation = _squadron_event(event)
        _squadron_check(stopped)
        if _squadron_fingerprint(os.fstat(handle.fileno())) != before:
            raise _SquadronUnavailable
        _squadron_check(stopped)
    _squadron_check(stopped)
    if _squadron_fingerprint(path.stat(follow_symlinks=False)) != before:
        raise _SquadronUnavailable
    _squadron_check(stopped)
    if _squadron_latest(journal_dir, stopped) != latest:
        raise _SquadronUnavailable
    _squadron_check(stopped)
    if _squadron_fingerprint(path.stat(follow_symlinks=False)) != before:
        raise _SquadronUnavailable
    _squadron_check(stopped)
    return observation


def squadron_observation(
    journal_dir: Path, *, commander_name: str | None, stopped: Callable[[], bool]
) -> SquadronObservation:
    """Read one complete, stable latest journal, never falling back to an older affiliation."""
    unknown = SquadronObservation("unknown")
    observation = unknown
    try:
        if type(commander_name) is str and commander_name.strip() and not stopped():
            observation = _read_squadron(journal_dir, commander_name, stopped)
    except Exception:  # noqa: BLE001 - private optional evidence cannot expose failures
        pass
    try:
        return unknown if stopped() else observation
    except Exception:  # noqa: BLE001 - a failed cancellation probe cannot admit evidence
        return unknown


def commander_name(journal_dir: Path | None) -> str | None:
    """Le nom du dernier commandant connecté, d'après les journaux les plus récents ; None sans journal lisible."""
    if journal_dir is None:
        return None
    try:
        paths = sorted((path for path in journal_dir.glob(JOURNAL_GLOB) if path.is_file()), reverse=True)
    except OSError:
        return None
    for path in paths[:MAX_FILES]:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for index, line in enumerate(handle):
                    if index >= MAX_LINES:
                        break
                    name = _name(line)
                    if name:
                        return name
        except OSError:
            continue
    return None


def pledged_power(journal_dir: Path | None) -> str | None:
    """La puissance à laquelle le joueur est engagé, d'après sa session la plus récente : l'événement `Powerplay`
    écrit au chargement, corrigé par un `PowerplayJoin`, `PowerplayDefect` ou `PowerplayLeave` survenu ensuite ;
    None sans journal lisible, ou si la dernière session le montre sans engagement."""
    if journal_dir is None:
        return None
    try:
        paths = sorted((path for path in journal_dir.glob(JOURNAL_GLOB) if path.is_file()), reverse=True)
    except OSError:
        return None
    for path in paths[:MAX_FILES]:
        loaded = False
        power: str | None = None
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"event"' not in line or '"Power' not in line and '"LoadGame"' not in line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    event = ev.get("event")
                    if event == "LoadGame":
                        loaded = True
                    elif event in ("Powerplay", "PowerplayJoin"):
                        power = canonical_power(ev.get("Power")) or power
                    elif event == "PowerplayDefect":
                        power = canonical_power(ev.get("ToPower")) or power
                    elif event == "PowerplayLeave":
                        power = None
        except OSError:
            continue
        if power:
            return power
        if loaded:  # une session complète sans engagement : le joueur n'a pas de puissance
            return None
    return None


def _name(line: str) -> str | None:
    if '"Commander"' not in line:
        return None
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    if not isinstance(ev, dict):
        return None
    if ev.get("event") == "Commander":
        value = ev.get("Name")
    elif ev.get("event") == "LoadGame":
        value = ev.get("Commander")
    else:
        return None
    return " ".join(value.split()) or None if isinstance(value, str) else None
