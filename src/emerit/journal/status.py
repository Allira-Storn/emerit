# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le fichier `Status.json` du jeu, en lecture seule : ta position sur un corps, ton véhicule, ta cible.

Le jeu le réécrit à chaque changement (une seule ligne JSON) ; il peut être lu pendant qu'il s'écrit : une lecture
illisible se refait au passage suivant. Les journaux ne donnent aucune position au Rhino (ni `Touchdown`, ni
coordonnées dans `MiningRefined`) : celle de ses récoltes vient d'ici (emplacements d'extraction au sol, D215).
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STATUS_FILE = "Status.json"
# les drapeaux du jeu (`Flags`, `Flags2`), ceux qu'Emerit lit
FLAG_DOCKED = 1 << 0
FLAG_LANDED = 1 << 1
FLAG_HAS_LAT_LONG = 1 << 21
FLAG_IN_MAIN_SHIP = 1 << 24
FLAG_IN_FIGHTER = 1 << 25
FLAG_IN_SRV = 1 << 26
FLAG2_ON_FOOT = 1 << 0


@dataclass(frozen=True, slots=True)
class SurfaceStatus:
    """Une lecture de `Status.json`. `vehicle` : « srv », « foot », « ship », « fighter » ou « » ; `latitude` et
    `longitude` n'existent que près d'un corps ; `radius` : le rayon du corps en mètres ; `destination` : le nom de la
    cible (traduit s'il l'est, sinon brut, tel que le jeu l'écrit), `destination_raw` son nom brut (`Name`),
    `destination_body` son corps (son identifiant dans le système), `destination_system` son système (son adresse)."""

    at: str
    body: str | None
    latitude: float | None
    longitude: float | None
    altitude: float | None
    heading: float | None
    radius: float | None
    vehicle: str
    destination: str | None = None
    destination_body: int | None = None
    destination_raw: str | None = None
    destination_system: int | None = None

    @property
    def on_surface(self) -> bool:
        """Une position sur un corps (près de lui, posé, dans le Rhino, à pied)."""
        return self.latitude is not None and self.longitude is not None and bool(self.body)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def parse_status(data: Any) -> SurfaceStatus | None:
    """Une lecture du fichier en `SurfaceStatus` ; None pour ce qui n'en est pas une (fichier vide, jeu fermé)."""
    if not isinstance(data, dict) or data.get("event") != "Status" or not isinstance(data.get("timestamp"), str):
        return None
    flags = data.get("Flags") if isinstance(data.get("Flags"), int) else 0
    flags2 = data.get("Flags2") if isinstance(data.get("Flags2"), int) else 0
    if flags2 & FLAG2_ON_FOOT:
        vehicle = "foot"
    elif flags & FLAG_IN_SRV:
        vehicle = "srv"
    elif flags & FLAG_IN_FIGHTER:
        vehicle = "fighter"
    elif flags & FLAG_IN_MAIN_SHIP:
        vehicle = "ship"
    else:
        vehicle = ""
    has_position = bool(flags & FLAG_HAS_LAT_LONG) or (
        _number(data.get("Latitude")) is not None and _number(data.get("Longitude")) is not None
    )
    destination = data.get("Destination") if isinstance(data.get("Destination"), dict) else {}
    name = destination.get("Name_Localised") or destination.get("Name")
    raw = destination.get("Name")
    body = destination.get("Body")
    system = destination.get("System")
    return SurfaceStatus(
        at=str(data["timestamp"]),
        body=str(data["BodyName"]) if isinstance(data.get("BodyName"), str) and data["BodyName"] else None,
        latitude=_number(data.get("Latitude")) if has_position else None,
        longitude=_number(data.get("Longitude")) if has_position else None,
        altitude=_number(data.get("Altitude")),
        heading=_number(data.get("Heading")),
        radius=_number(data.get("PlanetRadius")),
        vehicle=vehicle,
        destination=str(name) if isinstance(name, str) and name else None,
        destination_body=int(body) if isinstance(body, int) and not isinstance(body, bool) else None,
        destination_raw=str(raw) if isinstance(raw, str) and raw else None,
        destination_system=int(system) if isinstance(system, int) and not isinstance(system, bool) else None,
    )


def read_status(path: Path) -> SurfaceStatus | None:
    """Lit `Status.json` (en lecture seule) ; None s'il manque, s'il est vide ou en cours d'écriture."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    if not text.strip():
        return None
    try:
        return parse_status(json.loads(text))
    except ValueError:
        return None


class StatusWatcher:
    """Relit `Status.json` quand sa date change ; garde la dernière lecture valable (une lecture ratée, le fichier en
    cours d'écriture, ne l'efface pas). Sûr entre deux fils : la lecture se remplace d'un bloc."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stamp: tuple[float, int] | None = None
        self._latest: SurfaceStatus | None = None
        self._lock = threading.Lock()

    @property
    def latest(self) -> SurfaceStatus | None:
        return self._latest

    def poll(self) -> SurfaceStatus | None:
        try:
            info = self.path.stat()
        except OSError:
            return self._latest
        stamp = (info.st_mtime, info.st_size)
        with self._lock:
            if stamp == self._stamp:
                return self._latest
            status = read_status(self.path)
            if status is not None:
                self._stamp = stamp
                self._latest = status
            return self._latest
