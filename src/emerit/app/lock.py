# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Verrou de collecte : un seul processus doit lire les journaux et écrire les observations.

Le collecteur (commande `emerit collect` ou application) écrit un battement de cœur dans le dossier de
données ; un autre processus qui démarre le lit et, s'il est récent et vient d'un autre processus, renonce
à collecter pour ne pas rejouer deux fois les mêmes événements.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from emerit.powerplay import iso_utc, parse_timestamp

LOCK_NAME = "collector.lock"
DEFAULT_MAX_AGE_SECONDS = 180.0


def lock_path(data_dir: Path) -> Path:
    return data_dir / LOCK_NAME


def write_heartbeat(data_dir: Path, role: str, pid: int | None = None, now: datetime | None = None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = {"pid": pid if pid is not None else os.getpid(), "role": role, "at": iso_utc(now or datetime.now(UTC))}
    tmp = lock_path(data_dir).with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, lock_path(data_dir))


def read_heartbeat(data_dir: Path) -> dict[str, Any] | None:
    path = lock_path(data_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("at"), str):
        return None
    return data


def other_collector(
    data_dir: Path,
    *,
    pid: int | None = None,
    now: datetime | None = None,
    max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS,
) -> dict[str, Any] | None:
    """Return a recent heartbeat from a living peer, or None when the previous collector has exited."""
    data = read_heartbeat(data_dir)
    if data is None:
        return None
    if data.get("pid") == (pid if pid is not None else os.getpid()):
        return None
    try:
        age = ((now or datetime.now(UTC)) - parse_timestamp(data["at"])).total_seconds()
    except ValueError:
        return None
    if age > max_age_seconds or age < -max_age_seconds:
        return None
    try:
        other_pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        other_pid = 0
    if other_pid and not process_alive(other_pid):
        return None
    data["age_seconds"] = round(age, 1)
    return data


def process_alive(pid: int) -> bool:
    """Le processus `pid` tourne-t-il encore ? (Windows : handle ouvert et code STILL_ACTIVE ; ailleurs, signal 0.)"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, int(pid))  # QUERY_LIMITED | SYNCHRONIZE
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            known = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code)))
            return known and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def other_app(data_dir: Path, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Une autre fenêtre Emerit vivante sur ce dossier de données : battement récent d'un rôle « app » venant
    d'un autre processus encore en vie ; None sinon (battement absent, ancien, d'un collecteur en ligne de
    commande ou d'un processus mort)."""
    other = other_collector(data_dir, now=now)
    if other is None or other.get("role") != "app":
        return None
    try:
        pid = int(other.get("pid") or 0)
    except (TypeError, ValueError):
        return None
    return other if process_alive(pid) else None


def release(data_dir: Path, pid: int | None = None) -> None:
    """Retire le battement s'il appartient à ce processus."""
    data = read_heartbeat(data_dir)
    if data is not None and data.get("pid") == (pid if pid is not None else os.getpid()):
        try:
            lock_path(data_dir).unlink()
        except OSError:
            pass
