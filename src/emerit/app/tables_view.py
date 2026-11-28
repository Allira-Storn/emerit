# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ce que le tableau commun décide sans Qt : la clé
d'une colonne, les colonnes entièrement vides, tes choix de colonnes relus et écrits, les largeurs des colonnes, le nom
d'une ligne plié pour « Filtrer », et la couleur du « Changement » d'une ligne de la page « Au tick », lue de ses codes.

Le tableau (`tables_qt.DataTable`) montre ; ce module dit quoi, et se teste sans fenêtre."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from emerit import strategy, terms
from emerit.i18n import N_
from emerit.msg import Msg

# une cellule qui ne dit rien : vide, un tiret (« - » des pages de Stratégie), une inconnue (« ? ») ; une colonne qui
# n'a que celles-là est entièrement vide. Un calcul en cours (« … ») n'en est pas (D228, tranché par délégation) : une
# colonne en calcul reste à sa place, au lieu de disparaître puis de revenir en fin de calcul et de faire sauter la page
EMPTY_TEXTS = frozenset({"", "-", "–", "—", "?"})
# la couleur facultative d'une cellule, son quatrième élément : l'un de ces rôles
TONES = ("danger", "warn", "success", "muted")
# le « Changement » de la page « Au tick » (`strategy._tick_table`) : l'ordre d'une ligne dit à qui elle est ; 0, 1 et 4
# sont les tiens (une perte ou une baisse, une montée, une acquisition par ta puissance), 2, 3 et 5 ceux d'en face
OWN_ORDERS = frozenset({0, 1, 4})
CHANGE_COLUMN = strategy.TICK_COLUMNS.index(N_("Changement"))
# Stable key written by earlier versions for the faction gap column.
LEGACY_FACTION_GAP_KEY = "Écart (pts)"


def column_key(column: Any) -> str:
    """La clé d'une colonne, la même dans les deux langues : le gabarit français de son en-tête (« Déstabilisation
    {0} h » ne change pas avec la fenêtre de mesure), ou son texte."""
    key = column.template if isinstance(column, Msg) else str(column if column is not None else "")
    return LEGACY_FACTION_GAP_KEY if key == strategy.FACTION_GAP_LABEL else key


def is_empty(text: Any) -> bool:
    return str(text if text is not None else "").strip() in EMPTY_TEXTS


def empty_columns(rows: Sequence[Sequence[Any]], count: int) -> set[int]:
    """Les colonnes dont chaque cellule ne dit rien (`EMPTY_TEXTS`), sur les textes affichés de chaque ligne ; aucune
    sans ligne : un tableau vide ne juge pas ses colonnes."""
    if not rows:
        return set()
    return {
        column for column in range(count) if all(is_empty(row[column]) if column < len(row) else True for row in rows)
    }


def read_choices(stored: str | None) -> dict[str, bool]:
    """Tes choix de colonnes d'une page (`ui:table_columns:{genre}`), clé de colonne → montrée ; ce qui ne se lit pas
    ne compte pas."""
    if not stored:
        return {}
    try:
        data = json.loads(stored)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): bool(value) for key, value in data.items() if isinstance(value, bool)}


def write_choices(choices: Mapping[str, bool]) -> str:
    return json.dumps(dict(sorted(choices.items())), ensure_ascii=False)


def visible(index: int, key: str, empty: bool, choices: Mapping[str, bool]) -> bool:
    """Une colonne se montre selon ton choix s'il y en a un, sinon tant qu'elle n'est pas entièrement vide ; la
    première (le système) toujours."""
    if index == 0:
        return True
    if key in choices:
        return choices[key]
    return not empty


def choose(choices: Mapping[str, bool], key: str, shown: bool, empty: bool) -> dict[str, bool]:
    """Les choix après avoir coché ou décoché une colonne : un choix qui revient à ce que la colonne ferait d'elle-même
    (montrée si elle a une donnée, masquée si elle est vide) s'oublie ; la mémoire ne garde que ce qui en diffère."""
    updated = dict(choices)
    if shown == (not empty):
        updated.pop(key, None)
    else:
        updated[key] = shown
    return updated


def share_room(
    widths: Sequence[int],
    natural: Sequence[int],
    available: int,
    *,
    numeric: Collection[int] = (),
    fixed: Collection[int] = (),
) -> list[int]:
    """Des largeurs qui tiennent dans `available` (`widths`, chaque texte à son plafond ou en deçà), et la place qui
    reste (D228, tranché par délégation) : elle va d'abord aux colonnes coupées par « … » (plus étroites que leur
    contenu entier, `natural`), jusqu'à leur texte entier, au prorata de ce qui leur manque ; ce qui reste ensuite va à
    la dernière colonne de texte. Une colonne de chiffres (`numeric`) garde la largeur de son contenu : l'élargir
    allongerait le trajet de l'œil sans rien montrer, élargir un texte coupé montre ce qui était caché. Une colonne
    réglée à la main (`fixed`) et une colonne masquée (largeur 0) gardent la leur ; des largeurs qui ne tiennent pas
    restent telles quelles (le tableau défile)."""
    out = [max(0, int(width)) for width in widths]
    spare = available - sum(out)
    if spare <= 0:
        return out
    grows = [index for index, width in enumerate(out) if width > 0 and index not in fixed and index not in numeric]
    lacking = {index: max(0, int(natural[index]) - out[index]) for index in grows if index < len(natural)}
    wanted = sum(lacking.values())
    if wanted:
        if spare >= wanted:
            for index, missing in lacking.items():
                out[index] += missing
            spare -= wanted
        else:
            given = {index: spare * missing // wanted for index, missing in lacking.items()}
            # les quelques pixels de l'arrondi, un par colonne, à celles à qui il manque le plus
            rest = spare - sum(given.values())
            for index in sorted((i for i in lacking if lacking[i] > given[i]), key=lambda i: -lacking[i])[:rest]:
                given[index] += 1
            for index, extra in given.items():
                out[index] += extra
            return out
    if spare > 0 and grows:
        out[grows[-1]] += spare  # la dernière colonne de texte : le tableau prend toute la largeur de sa vue
    return out


def fold(text: Any) -> str:
    """Un nom tel que « Filtrer » le compare : sans accents, sans égard à la casse (le pliage de la recherche)."""
    return terms.fold(text)


def bare_name(text: Any) -> str:
    """Le nom d'un système sans la marque de cible qui le précède (« ★ Lointain » → « Lointain »)."""
    name = str(text or "")
    for mark in strategy.TARGET_MARKS.values():
        name = name.removeprefix(f"{mark} ")
    return name


def matches(name: Any, needle: str) -> bool:
    """Le nom contient-il ce que « Filtrer » cherche (`needle`, déjà plié) ? Tout passe sans recherche."""
    return not needle or needle in fold(name)


def change_tone(row: Mapping[str, Any]) -> str | None:
    """La couleur du « Changement » d'une ligne « Au tick », de ses codes (`change_key`, `order`) et jamais de son
    texte : `danger` pour tes pertes et tes baisses, `success` pour tes montées et les chutes adverses, `warn` pour les
    montées adverses ; une acquisition, `success` pour ta puissance, `warn` pour une autre."""
    key = row.get("change_key")
    own = row.get("order") in OWN_ORDERS
    if key in ("lost", "down"):
        return "danger" if own else "success"
    if key in ("up", "acquired"):
        return "success" if own else "warn"
    return None


def with_tone(cell: Sequence[Any], tone: str | None) -> list[Any]:
    """Une cellule [texte, clé, infobulle, couleur] avec cette couleur."""
    text, key, tip, _tone = (list(cell) + [None] * 4)[:4]
    return [text, key, tip, tone]


def with_change_tones(data: Mapping[str, Any]) -> dict[str, Any]:
    """La page « Au tick » avec la couleur de chaque « Changement », calculée ici d'après les codes des lignes : le
    moteur ne change pas, et le rapport Powerplay, qui lit ces lignes par leurs clés, non plus."""
    rows: list[dict[str, Any]] = []
    for row in data.get("rows") or []:
        cells = list(row.get("cells") or [])
        tone = change_tone(row)
        if tone is not None and CHANGE_COLUMN < len(cells):
            cells[CHANGE_COLUMN] = with_tone(cells[CHANGE_COLUMN], tone)
        rows.append({**row, "cells": cells})
    return {**data, "rows": rows}
