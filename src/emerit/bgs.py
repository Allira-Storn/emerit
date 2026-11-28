# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""États BGS des factions : une seule écriture pour le journal, EDDN et Spansh, et un libellé lisible.

Le journal écrit « InfrastructureFailure », Spansh « Infrastructure Failure » : la table des candidats montrait
les deux (19/09/2026). Emerit range la forme du journal, sans espace, et l'affiche dans les termes d'un client
(`emerit.terms`, famille `bgs_state`) ; allégeances et gouvernements ont aussi les leurs (familles `allegiance` et
`government`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from emerit import rank_prose as prose
from emerit import terms
from emerit.i18n import N_, Lang, french_of, tr
from emerit.msg import Msg

_NOT_ALNUM = re.compile(r"[\W_]+")


def roster_names(packet: dict, *, spansh: bool = False) -> frozenset[str] | None:
    """Return the names of an intact source roster before normalization discards unreadable members."""
    members = packet.get("factions" if spansh else "Factions")
    owner = packet.get("controllingFaction" if spansh else "SystemFaction")
    key = "name" if spansh else "Name"
    if not isinstance(members, list) or not members:
        return None
    names = set()
    for member in members:
        name = member.get(key) if isinstance(member, dict) else None
        if not isinstance(name, str) or not name.strip():
            return None
        names.add(name)
    folded = {name.casefold() for name in names}
    if len(folded) != len(members):
        return None
    if owner is not None:
        name = owner.get(key) if isinstance(owner, dict) else None
        if not isinstance(name, str) or name.casefold() not in folded:
            return None
    return frozenset(names)


def game_word(value: Any) -> str | None:
    """Mot du jeu débarrassé de son habillage (« $government_Corporate; » -> « Corporate », « Prison Colony » ->
    « PrisonColony ») ; None si vide ou « None »."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("$") and text.endswith(";"):
        text = text[1:-1].split("_", 1)[-1]
    text = text.replace(" ", "")
    return text if text and text != "None" else None


def faction_key(name: Any) -> str:
    """Nom de faction réduit à ses lettres et chiffres, en minuscules : « MA Corp » et « M.A. Corp. » se
    rejoignent (la faction saisie pour l'escadron le 21/09/2026 ne ressemblait pas à celle du jeu)."""
    if not isinstance(name, str):
        return ""
    return _NOT_ALNUM.sub("", name.casefold())


def same_faction(first: Any, second: Any) -> bool:
    """Deux écritures du même nom de faction, à la ponctuation, aux espaces et à la casse près."""
    key = faction_key(first)
    return bool(key) and key == faction_key(second)


def bgs_state(value: Any) -> str | None:
    """Nom d'état normalisé (« Infrastructure Failure » -> « InfrastructureFailure ») ; None si vide."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().replace(" ", "")


def state_key(value: Any) -> str | None:
    """La clé d'un état BGS, quelle que soit son écriture (« Civil Liberty », « CivilLiberty », « Terrorism » ->
    « TerroristAttack ») : celle de game_terms.toml, sinon la forme normalisée (`bgs_state`) ; None si vide."""
    state = bgs_state(value)
    if state is None:
        return None
    return terms.canonical("bgs_state", state) or state


def bgs_states(values: Iterable[Any] | None) -> list[str]:
    """Liste d'états normalisés, sans doublon ni vide, dans l'ordre reçu."""
    out: list[str] = []
    for value in values or ():
        state = bgs_state(value)
        if state and state not in out:
            out.append(state)
    return out


def active_states_observed(display: Any, active: Any, field: str | None = None) -> bool:
    """Whether the source actually declares a complete, consistent active state list."""
    state = bgs_state(display)
    if active is None:
        return state == "None"
    if not isinstance(active, list):
        return False
    values = active if field is None else [item.get(field) if isinstance(item, dict) else None for item in active]
    if any(not bgs_state(value) for value in values):
        return False
    states = set(bgs_states(values)) - {"None"}
    return state is None or state in (states or {"None"})


# la phrase d'Emerit pour un système sans état : dans la langue de l'interface à l'affichage (`lang=None`), en
# français dans la fiche et le terminal ; un message dit la sienne dans sa langue (`msg.States`)
NO_STATE_WORDS = N_("aucun état")


def _no_state(lang: str | None, *, ui_lang: Lang | None = None) -> str:
    if ui_lang is not None:
        return ui_lang.tr(NO_STATE_WORDS)
    if prose.is_structured():
        return prose.text(NO_STATE_WORDS)
    return tr(NO_STATE_WORDS) if lang is None else NO_STATE_WORDS


def state_label(value: Any, lang: str | None, *, ui_lang: Lang | None = None) -> str:
    """Un état BGS dans les termes d'un client (« InfrastructureFailure » -> « Infrastructure Failure », famille
    `bgs_state` de game_terms.toml) ; « None » -> « aucun état ». `lang` : celle des termes (None : ceux de
    l'affichage ; une couche qui compose un message la passe toujours)."""
    state = bgs_state(value)
    if state is None:
        return "?"
    if state == "None":
        return _no_state(lang) if ui_lang is None else _no_state(lang, ui_lang=ui_lang)
    if ui_lang is not None:
        return terms.term("bgs_state", state, lang)
    return prose.term("bgs_state", state, lang)


def states_label(values: Iterable[Any] | None, lang: str | None, *, ui_lang: Lang | None = None) -> str:
    """États actifs lisibles, séparés par des virgules ; « aucun état » pour une liste vide ou « None »."""
    states = [s for s in bgs_states(values) if s != "None"]
    if ui_lang is not None:
        return (
            ", ".join(state_label(s, lang, ui_lang=ui_lang) for s in states)
            if states
            else _no_state(lang, ui_lang=ui_lang)
        )
    if prose.is_structured():
        return prose.join(", ", (state_label(s, lang) for s in states)) if states else _no_state(lang)
    return ", ".join(state_label(s, lang) for s in states) if states else _no_state(lang)


# --- juridiction de la faction suivie ------------------------------------------------------------------------
# chez la faction suivie, quand tuer y est un crime (décision 6) : la règle suit la victime ; la carte de Stratégie, la
# fiche et l'écran Ici le disent avec les mêmes mots, que la fenêtre traduit (Discord et le terminal gardent le
# français). Deux phrases pour l'élision française (« de Li Yong-Rui », « d'Aisling Duval ») : une traduction garde
# ses trous. Ici, et non dans `strategy`, pour que la fiche s'en serve sans importer l'onglet.
JURISDICTION_WORDS = N_(
    "⚠ {faction} fait la loi ici : ne tire que sur les agents de {power}, jamais sur la police ni sur ses vaisseaux."
)
JURISDICTION_ELIDED_WORDS = N_(
    "⚠ {faction} fait la loi ici : ne tire que sur les agents d'{power}, jamais sur la police ni sur ses vaisseaux."
)
JURISDICTION_ANY_WORDS = N_(
    "⚠ {faction} fait la loi ici : ne tire que sur les agents des autres puissances, jamais sur la police ni sur ses"
    " vaisseaux."
)
VOWELS = frozenset("aeiouyàâäéèêëîïôöùûüœæ")


def _same(text: str) -> str:
    return text


def of_name(name: str) -> str:
    """« de Li Yong-Rui », « d'Arissa Lavigny-Duval » : l'élision devant une voyelle (`i18n.french_of`)."""
    return french_of(name)


def jurisdiction_msg(faction: str, power: str | None) -> Msg:
    """L'avertissement de `jurisdiction_warning` en message, rendu dans la langue de qui le montre (une carte de
    Stratégie)."""
    if power:
        words = JURISDICTION_ELIDED_WORDS if of_name(power).startswith("d'") else JURISDICTION_WORDS
        return Msg(words, faction=faction, power=power)
    return Msg(JURISDICTION_ANY_WORDS, faction=faction)


def jurisdiction_warning(faction: str, power: str | None, translate: Any = _same) -> str:
    """Explain the local jurisdiction when attacking police or ships belonging to the followed faction would
    conflict with the selected activity.
    """
    if power:
        words = JURISDICTION_ELIDED_WORDS if of_name(power).startswith("d'") else JURISDICTION_WORDS
        return str(translate(words)).format(faction=faction, power=power)
    return str(translate(JURISDICTION_ANY_WORDS)).format(faction=faction)


def jurisdiction_detail_msg(faction: str, power: str | None, detail: Any) -> Msg:
    """Compose the owned warning and detail without editing rendered punctuation."""
    if not detail:
        return jurisdiction_msg(faction, power)
    if power:
        words = (
            N_(
                "⚠ {faction} fait la loi ici : ne tire que sur les agents d'{power}, jamais sur la police ni sur ses"
                " vaisseaux ; {detail}"
            )
            if of_name(power).startswith("d'")
            else N_(
                "⚠ {faction} fait la loi ici : ne tire que sur les agents de {power}, jamais sur la police ni sur ses"
                " vaisseaux ; {detail}"
            )
        )
        return Msg(words, faction=faction, power=power, detail=detail)
    return Msg(
        N_(
            "⚠ {faction} fait la loi ici : ne tire que sur les agents des autres puissances, jamais sur la"
            " police ni sur ses vaisseaux ; {detail}"
        ),
        faction=faction,
        detail=detail,
    )
