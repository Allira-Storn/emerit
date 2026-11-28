# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Calendrier et vocabulaire Powerplay : cycle hebdomadaire, états émis par le jeu, alias de puissances."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from emerit.i18n import N_

# Le cycle Powerplay se résout le jeudi à 07:00 UTC. Le 1er janvier 1970 était un jeudi :
# les cycles sont donc numérotés depuis le jeudi 1er janvier 1970 07:00 UTC.
CYCLE_LENGTH = timedelta(days=7)
CYCLE_EPOCH = datetime(1970, 1, 1, 7, 0, tzinfo=UTC)

# Seuls états écrits par le jeu dans PowerplayState (journaux et EDDN, vérifié le 14 septembre 2026).
POWERPLAY_STATES: tuple[str, ...] = ("Unoccupied", "Exploited", "Fortified", "Stronghold")
# leurs noms viennent des termes du jeu (`emerit.terms`, famille `pp_state`) : une phrase française ne dit jamais
# « un Fortified », elle passe `lang="fr"` tant que ses termes ne suivent pas le réglage

# Le jeu abrège une seule puissance ; Spansh reprend la même abréviation.
POWER_ALIASES: dict[str, str] = {"A. Lavigny-Duval": "Arissa Lavigny-Duval"}
_SHORT_OFFSET = re.compile(r"[+-]\d{2}$")


def parse_timestamp(value: str) -> datetime:
    """Analyse un horodatage ISO 8601 en datetime UTC.

    Accept UTC timestamps with optional fractional seconds and numeric zone offsets.
    (recherche Spansh), `2026-09-14T21:34:39+02:00`.
    """
    text = value.strip()
    if len(text) > 10 and text[10] == " ":
        text = text[:10] + "T" + text[11:]
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    elif _SHORT_OFFSET.search(text):
        text += ":00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return iso_utc(datetime.now(UTC))


def cycle_id(moment: datetime) -> int:
    """Numéro du cycle Powerplay contenant `moment` (limites le jeudi 07:00 UTC)."""
    return int((moment.astimezone(UTC) - CYCLE_EPOCH) // CYCLE_LENGTH)


def cycle_start(cycle: int) -> datetime:
    return CYCLE_EPOCH + cycle * CYCLE_LENGTH


def canonical_power(name: str | None) -> str | None:
    if not name:
        return None
    return POWER_ALIASES.get(name, name)


# La cible Powerplay de la puissance (Focused Undermining : le système que ta puissance désigne chaque jour, +25 % de
# mérites de sape) : un seul nom partout, « cible Powerplay de {puissance} », et un seul signe, le viseur. ★ et ☆
# restent aux cibles d'escadron et perso.
FOCUS_MARK = "⌖"  # U+2316, rendu par Segoe UI Symbol (vérifié en capture) ; la fenêtre dessine aussi son pictogramme
FOCUS_NAME = N_("cible Powerplay de {0}")
FOCUS_NAME_ELIDED = N_("cible Powerplay d'{0}")  # devant une voyelle : « d'Arissa Lavigny-Duval »
OWN_POWER_WORDS = N_("ta puissance")
_ELIDED = "aàâeéèêëiîïoôuùûü"


def _same(text: str) -> str:
    return text


def power_words(power: str | None, translate: Any = _same) -> str:
    """Le nom de ta puissance tel que l'interface le dit (« Arissa Lavigny-Duval »), « ta puissance » sans lui."""
    return canonical_power(power) or str(translate(OWN_POWER_WORDS))


def focus_name(power: str | None, translate: Any = _same, *, mark: bool = False) -> str:
    """« cible Powerplay d'Arissa Lavigny-Duval », « cible Powerplay de Li Yong-Rui », « cible Powerplay de ta
    puissance » sans puissance connue ; `mark` : précédée du viseur (« ⌖ cible Powerplay de … »), pour les textes sans
    image (Discord, terminal, infobulles, cellules). Le seul nom de la cible du jour de la puissance."""
    name = canonical_power(power)
    if name and name[:1].lower() in _ELIDED:
        text = str(translate(FOCUS_NAME_ELIDED)).format(name)
    else:
        text = str(translate(FOCUS_NAME)).format(name or str(translate(OWN_POWER_WORDS)))
    return f"{FOCUS_MARK} {text}" if mark else text


def present_powers(ev: Any) -> frozenset[str] | None:
    """Les puissances présentes dans un système, d'après un saut ou une arrivée du journal : celles de `Powers` et
    celles de `PowerplayConflictProgress`, sous leur nom complet ; None quand l'événement n'écrit ni l'un ni l'autre
    (journal ancien, relevé incomplet), ce qui ne dit rien."""
    if not isinstance(ev, dict) or ("Powers" not in ev and "PowerplayConflictProgress" not in ev):
        return None
    names: set[str] = set()
    for name in ev.get("Powers") or []:
        if isinstance(name, str) and name:
            names.add(str(canonical_power(name)))
    for entry in ev.get("PowerplayConflictProgress") or []:
        if isinstance(entry, dict) and isinstance(entry.get("Power"), str) and entry["Power"]:
            names.add(str(canonical_power(entry["Power"])))
    return frozenset(names)


def stored_powers(powers: Any, conflict: Any = None) -> frozenset[str] | None:
    """Read named powers from stored presence and acquisition counters. Missing or empty lists signify unknown."""

    def decoded(value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return None
        return value

    listed, progress = decoded(powers), decoded(conflict)
    if not isinstance(listed, list | tuple) and not isinstance(progress, list):
        return None
    names = {str(canonical_power(name)) for name in listed or () if isinstance(name, str) and name}
    for entry in progress if isinstance(progress, list) else ():
        if isinstance(entry, dict) and isinstance(entry.get("Power"), str) and entry["Power"]:
            names.add(str(canonical_power(entry["Power"])))
    return frozenset(names) if names else None


def can_acquire(powers: frozenset[str] | None, my_power: str | None) -> bool:
    """Return whether the power can acquire this unoccupied system. A known list of present powers must include it.
    An unknown list leaves acquisition possible.
    """
    if powers is None:
        return True
    return bool(my_power) and str(canonical_power(my_power)) in powers


def activity_for(
    controlling_power: str | None,
    state: str | None,
    my_power: str,
    hostile_states: tuple[str, ...] | frozenset[str],
    powers: frozenset[str] | None = None,
) -> str | None:
    """Activité Powerplay d'une vente dans ce système pour ta puissance : undermining, reinforcement, acquisition.
    `powers` : les puissances présentes (`present_powers`) ; un système inoccupé où la tienne ne figure pas n'est pas
    une acquisition pour elle."""
    if state is None:
        return None
    if controlling_power == my_power:
        return "reinforcement"
    if controlling_power and state in hostile_states:
        return "undermining"
    if state == "Unoccupied":
        return "acquisition" if can_acquire(powers, my_power) else None
    return None
