# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Powerplay control-point wording used only while rendering the window."""

from __future__ import annotations

from emerit.i18n import N_, Lang

# Map exact message identifiers, never translated prose; the original messages stay available to Discord and CLI.
CONTROL_TEMPLATES = {
    N_("renforcement {0}, déstabilisation réelle {1}, érosion du tick {2} pts"): N_(
        "renforcement {0}, déstabilisation réelle {1}, érosion du tick {2} PC"
    ),
    N_("{0} pts en {1}, renforcement {2}"): N_("{0} PC en {1}, renforcement {2}"),
    N_("{0} pts ({1} de la bande)"): N_("{0} PC ({1} de la bande)"),
    N_(
        "Déstabilisation réelle de {0} pts ce cycle, mais aucune fenêtre mesurée (relevé juste "
        "après le tick) : la chute au tick n'est qu'une projection au rythme {1}."
    ): N_(
        "Déstabilisation réelle de {0} PC ce cycle, mais aucune fenêtre mesurée (relevé juste "
        "après le tick) : la chute au tick n'est qu'une projection au rythme {1}."
    ),
    N_(
        "Déstabilisation réelle de {0} pts ce cycle, mais relevé vieux de {1} : la chute au tick "
        "n'est qu'une projection au rythme {2}."
    ): N_(
        "Déstabilisation réelle de {0} PC ce cycle, mais relevé vieux de {1} : la chute au tick "
        "n'est qu'une projection au rythme {2}."
    ),
    N_("Sous son plancher de {0} pts : sans renforcement, {1} redevient inoccupé au tick."): N_(
        "Sous son plancher de {0} PC : sans renforcement, {1} redevient inoccupé au tick."
    ),
    N_("Sous son plancher de {0} pts : sans renforcement, {1} descend en {2} au tick."): N_(
        "Sous son plancher de {0} PC : sans renforcement, {1} descend en {2} au tick."
    ),
    N_("Sous son plancher d'au moins {0} pts : sans renforcement, {1} redevient inoccupé au tick."): N_(
        "Sous son plancher d'au moins {0} PC : sans renforcement, {1} redevient inoccupé au tick."
    ),
    N_("Sous son plancher d'au moins {0} pts : sans renforcement, {1} descend en {2} au tick."): N_(
        "Sous son plancher d'au moins {0} PC : sans renforcement, {1} descend en {2} au tick."
    ),
    N_("Déstabilisation de {0} pts en {1}, contre {2} de renforcement."): N_(
        "Déstabilisation de {0} PC en {1}, contre {2} de renforcement."
    ),
    N_("{0} pts au rythme {1}"): N_("{0} PC au rythme {1}"),
    N_("{0} pts ≈ {1} mérites"): N_("{0} PC ≈ {1} mérites"),
    N_("Il faut au moins {0} pts de renforcement net avant jeudi 07:00 UTC."): N_(
        "Il faut au moins {0} PC de renforcement net avant jeudi 07:00 UTC."
    ),
    N_("du cycle (déstabilisation nette {0} pts/h)"): N_("du cycle (déstabilisation nette {0} PC/h)"),
    N_("du cycle (renforcement net {0} pts/h)"): N_("du cycle (renforcement net {0} PC/h)"),
    N_("des {1} (déstabilisation nette {0} pts/h)"): N_("des {1} (déstabilisation nette {0} PC/h)"),
    N_("des {1} (renforcement net {0} pts/h)"): N_("des {1} (renforcement net {0} PC/h)"),
    N_("tombe au tick pour ≈ {0} pts de déstabilisation nette"): N_(
        "tombe au tick pour ≈ {0} PC de déstabilisation nette"
    ),
    N_("tient : ≈ {0} pts de déstabilisation nette pour le faire tomber"): N_(
        "tient : ≈ {0} PC de déstabilisation nette pour le faire tomber"
    ),
    N_("Acquis il y a {0} j : marge de {1} pts seulement."): N_("Acquis il y a {0} j : marge de {1} PC seulement."),
    N_("En {0} : déstabilisation {1} pts, renforcement {2}."): N_("En {0} : déstabilisation {1} PC, renforcement {2}."),
    N_("{0} pts nets ≈ {1} mérites"): N_("{0} PC nets ≈ {1} mérites"),
    N_("acquis au tick si l'avance tient (+{0} pts)"): N_("acquis au tick si l'avance tient (+{0} PC)"),
    N_("{0} suit à {1} pts : la course reste ouverte jusqu'au tick."): N_(
        "{0} suit à {1} PC : la course reste ouverte jusqu'au tick."
    ),
    N_("{0} mène : {1} pts pour repasser devant"): N_("{0} mène : {1} PC pour repasser devant"),
    N_("{0} pts pour atteindre le seuil d'acquisition"): N_("{0} PC pour atteindre le seuil d'acquisition"),
    N_("Progression {0} : {1} du seuil de {2} pts."): N_("Progression {0} : {1} du seuil de {2} PC."),
    N_("{0} ({1} pts)"): N_("{0} ({1} PC)"),
    N_(
        "La sape Powerplay atteint {0} pts en {1} h. Ce chiffre ne permet pas "
        "d’attribuer une baisse d’influence à une attaque."
    ): N_(
        "La sape Powerplay atteint {0} PC en {1} h. Ce chiffre ne permet pas "
        "d’attribuer une baisse d’influence à une attaque."
    ),
    N_("{0} pts/h de déstabilisation"): N_("{0} PC/h de déstabilisation"),
    N_("{0} pts/h de renforcement"): N_("{0} PC/h de renforcement"),
    N_("Marge (pts)"): N_("Marge (PC)"),
    N_("Au tick (pts)"): N_("Au tick (PC)"),
}


class ControlUnitsLang(Lang):
    """Render known Powerplay templates with explicit units in the window."""

    def __init__(self, base: Lang) -> None:
        super().__init__(base.code, base._catalogue, base.strict)

    def tr(self, text: str) -> str:
        return super().tr(CONTROL_TEMPLATES.get(text, text))


def control_units(lang: Lang) -> Lang:
    """Keep the selected language and catalogue while rendering interface-only units."""
    return ControlUnitsLang(lang) if isinstance(lang, Lang) and not isinstance(lang, ControlUnitsLang) else lang
