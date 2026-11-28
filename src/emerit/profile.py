# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Le profil effectif du joueur : sa puissance et son lieu de départ, sans rien exiger dans `.env` (décision D163).

Ordre de résolution de la puissance : le choix mémorisé dans la base (`ui:power`, « Ce que j'évalue » des
Destinations), sinon `EMERIT_POWER` si renseigné, sinon la puissance lue dans les journaux les plus récents
(`emerit.journal.identity`), sinon rien — l'application le demande alors au premier lancement. C'est l'ordre de la
fenêtre (`AppEngine.start`), comme pour le pad : la ligne de commande calcule la même puissance, donc le même
périmètre des envois Discord (la configuration passait avant le choix de la fenêtre, 01/10/2026). Le lieu de départ :
`EMERIT_REFERENCE_SYSTEM`, sinon le siège de la puissance (`[powerplay.headquarters]` des règles), sinon rien. Le
pad de ton vaisseau : le choix mémorisé dans la fenêtre (`ui:required_pad`, « Ce que j'évalue » des Destinations),
sinon `EMERIT_REQUIRED_PAD` — l'ordre de la fenêtre, pour que la ligne de commande évalue et dise le même pad
qu'elle. Le dossier des journaux : celui que tu as choisi dans la fenêtre (`ui:journal_dir`, écran Réglages) quand il
existe, sinon celui de la configuration ; la fenêtre l'applique à son lancement, sauf dossier donné sur sa ligne de
commande.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from emerit.catalog import PAD_RANK
from emerit.config import Settings, holds_data_dir
from emerit.journal import identity
from emerit.powerplay import canonical_power
from emerit.rules import GameRules

POWER_META_KEY = "ui:power"  # le choix fait dans la fenêtre (onglet Candidats) ; aussi `AppEngine.POWER_META_KEY`
PAD_META_KEY = "ui:required_pad"  # le pad de ton vaisseau choisi dans la fenêtre ; aussi `AppEngine.PAD_META_KEY`
JOURNAL_DIR_META_KEY = "ui:journal_dir"  # le dossier des journaux choisi dans la fenêtre (écran Réglages)
# pourquoi un dossier ne peut pas être celui des journaux (`journal_dir_refusal`)
NOT_A_FOLDER, HOLDS_DATA = "missing", "data"


@dataclass(frozen=True, slots=True)
class JournalSelection:
    """An existing selector actually applied a saved folder to this exact Settings."""

    settings: Settings


def normalize_power(value: str) -> str:
    """Normalize an explicit power choice without resolving its origin."""
    canonical = canonical_power(value) or value.strip()
    if not canonical:
        raise ValueError("puissance vide")
    return canonical


def _stored(conn: sqlite3.Connection | None, key: str) -> str | None:
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    value = str(row[0]).strip() if row and row[0] else ""
    return value or None


def stored_power(conn: sqlite3.Connection | None) -> str | None:
    """La puissance choisie dans la fenêtre, mémorisée en base ; None sans base ou sans choix."""
    return _stored(conn, POWER_META_KEY)


def stored_pad(conn: sqlite3.Connection | None) -> str | None:
    """Le pad de ton vaisseau choisi dans la fenêtre, mémorisé en base ; None sans base, sans choix ou illisible."""
    value = _stored(conn, PAD_META_KEY)
    return value if value in PAD_RANK else None


def journal_dir_refusal(folder: Path, data_dir: Path) -> str | None:
    """Pourquoi ce dossier ne peut pas être celui des journaux : `NOT_A_FOLDER` (il n'existe pas), `HOLDS_DATA` (le
    dossier des données d'Emerit s'y trouverait : Emerit n'écrit jamais dans le dossier du jeu) ; None s'il convient."""
    if not folder.is_dir():
        return NOT_A_FOLDER
    if holds_data_dir(folder, data_dir):
        return HOLDS_DATA
    return None


def stored_journal_dir(conn: sqlite3.Connection | None) -> Path | None:
    """Le dossier des journaux choisi dans la fenêtre, mémorisé en base ; None sans base ou sans choix."""
    value = _stored(conn, JOURNAL_DIR_META_KEY)
    return Path(value).expanduser() if value else None


def with_journal_dir(
    settings: Settings,
    conn: sqlite3.Connection | None,
    *,
    received: Callable[[JournalSelection], None] | None = None,
) -> Settings:
    """`settings` avec le dossier des journaux choisi dans la fenêtre, quand il y en a un et qu'il convient encore
    (`journal_dir_refusal`) ; sinon `settings` tel quel : un choix devenu invalide ne remplace jamais la
    configuration."""
    chosen = stored_journal_dir(conn)
    if chosen is None or chosen == settings.journal_dir or journal_dir_refusal(chosen, settings.data_dir):
        return settings
    effective = replace(settings, journal_dir=chosen)
    if received is not None:
        try:
            received(JournalSelection(effective))
        except Exception:
            pass  # Optional provenance cannot discard the legitimate selected settings.
    return effective


def resolve_power(
    settings: Settings, conn: sqlite3.Connection | None = None, journal_dir: Path | None = None
) -> str | None:
    """La puissance effective : choix mémorisé dans la fenêtre, puis configuration, puis journaux ; None si rien ne la
    dit. L'ordre de la fenêtre, qui applique au lancement le choix mémorisé sur la configuration."""
    stored = stored_power(conn)
    if stored:
        return stored
    if settings.power:
        return settings.power
    return identity.pledged_power(journal_dir if journal_dir is not None else settings.journal_dir)


def default_reference(power: str | None, rules: GameRules) -> str:
    """Le siège de la puissance, lieu de départ tant que rien d'autre n'est connu ; vide sans puissance."""
    if not power:
        return ""
    return rules.headquarters.get(power, "")


# d'où vient ton point de départ (`departure`) : le système choisi dans Destinations, ta position, ou le profil
DEPARTURE_CHOSEN, DEPARTURE_COMMANDER, DEPARTURE_PROFILE = "choisi", "commandant", "profil"


def departure(chosen: str | None, live_system: str | None, settings: Settings, rules: GameRules) -> tuple[str, str]:
    """Ton point de départ et son origine, un seul calcul pour la fenêtre (distances, écran Stratégie) et pour le
    périmètre des envois Discord (décision 8), dans la fenêtre comme en ligne de commande : le système choisi dans
    Destinations (`ui:reference_system`, « choisi »), sinon ta position (« commandant » : le système courant de la
    fenêtre, ou en ligne de commande le dernier relevé dans tes journaux en base), sinon celui du profil (« profil » :
    la configuration, sinon le siège de ta puissance ; vide sans l'un ni l'autre)."""
    picked = (chosen or "").strip()
    if picked:
        return picked, DEPARTURE_CHOSEN
    current = (live_system or "").strip()
    if current:
        return current, DEPARTURE_COMMANDER
    return settings.reference_system or default_reference(settings.power, rules), DEPARTURE_PROFILE


def complete(settings: Settings, rules: GameRules, conn: sqlite3.Connection | None = None) -> Settings:
    """`settings` avec la puissance résolue (`resolve_power` : le choix de la fenêtre avant la configuration), le lieu
    de départ quand la configuration ne le donne pas, et le pad de ton vaisseau mémorisé par la fenêtre quand il y en
    a un."""
    power = resolve_power(settings, conn)
    reference = settings.reference_system or default_reference(power, rules)
    pad = stored_pad(conn) or settings.required_pad
    if power == settings.power and reference == settings.reference_system and pad == settings.required_pad:
        return settings
    return replace(settings, power=power or "", reference_system=reference, required_pad=pad)
