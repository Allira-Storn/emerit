# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent complete reboot mission cells and declared pure variations."""

from __future__ import annotations

from dataclasses import replace

from emerit import sheet

KEY = "rules-activity-7265626f6f745f6d697373696f6e73"
OPAQUE = "  A.B ÉTHOS & <Power>  "
OTHER = " Other.Power & <Cible> "
NOTE = "  Note. reçue & <lieu> — garder 1.2345 et MAJUSCULES  "
UNKNOWN = "  Inconnu.Clef & <Équipement>  "
DETAIL = {
    "fr": "missions Odyssée de la catégorie « Soutien » ; valeur fixe quelle que soit la récompense choisie",
    "en": (
        "Odyssey missions in the category labelled “Soutien” in French; a fixed value regardless of the reward chosen"
    ),
}
TITLE = {"fr": "Missions de redémarrage", "en": "Complete Restore/Reactivate Missions"}
COLUMNS = {"fr": ("Règle", "Ce qu'elle dit", "D'où elle vient"), "en": ("Rule", "What it says", "Source")}
EMPTY_ETHOS = {
    "fr": "aucun : cette activité n'est pas dans l'éthos de ta puissance",
    "en": "none: this activity is not part of your power's ethos",
}
NEEDS = {
    "fr": {
        "res": "un RES",
        "megaship": "un mégavaisseau",
        "orbital_port": "un port orbital",
        "settlement": "une colonie",
        "market": "un marché",
        "rings": "des anneaux",
        "station": "une station",
    },
    "en": {
        "res": "a RES",
        "megaship": "a megaship",
        "orbital_port": "an orbital port",
        "settlement": "a settlement",
        "market": "a market",
        "rings": "rings",
        "station": "a station",
    },
}
LEGALITY = {
    "fr": {
        "legal": "légale",
        "illegal": "illégale",
        "reinforcement_only": "légale chez toi seulement",
        "if_not_caught": "illégale si on te voit",
    },
    "en": {
        "legal": "legal",
        "illegal": "illegal",
        "reinforcement_only": "legal only in your power's systems",
        "if_not_caught": "illegal if you are seen",
    },
}
PASSIVE = {
    "fr": {
        "very_low": "demande une attention constante",
        "low": "demande de l'attention",
        "none": "demande de l'attention",
        "moderate": "se mène sans y penser par moments",
        "high": "tourne presque toute seule",
    },
    "en": {
        "very_low": "requires constant attention",
        "low": "requires attention",
        "none": "requires attention",
        "moderate": "needs little attention at times",
        "high": "needs almost no attention",
    },
}


def effect(key, client):
    """Delegate only canonical game-term markers, never product presentation."""
    return sheet.marked_term("effect", key, client)


def expected_section(code, client, *, navigation=False, legacy=False, detail=True, rows=None):
    shown = "fr" if legacy else code
    if rows is None:
        rows = (
            [
                [
                    "Où elle paie",
                    effect("acquisition", client) + ", " + effect("reinforcement", client),
                    "fil « Powerplay 2.0 Activities »",
                ],
                ["Ce qu'il faut sur place", "une colonie", "ce qu'Emerit sait voir dans un système"],
                ["Éthos de ta puissance", EMPTY_ETHOS["fr"], "liste communautaire"],
                ["Comment elle se mène", "légale, se mène sans y penser par moments, à pied", "fiche SOTL"],
                [
                    "Ce qu'elle paie",
                    "pas encore mesurée chez toi" if legacy else "aucun rendement chiffré présenté ici",
                    "aucune de tes remises ne la porte" if legacy else "-",
                ],
            ]
            if shown == "fr"
            else [
                [
                    "Where it earns merits",
                    effect("acquisition", client) + ", " + effect("reinforcement", client),
                    "“Powerplay 2.0 Activities” thread",
                ],
                ["What you need there", "a settlement", "what Emerit can identify in a system"],
                ["Your power's ethos", EMPTY_ETHOS["en"], "community list"],
                ["How it is carried out", "legal, needs little attention at times, on foot", "SOTL reference card"],
                ["What it earns", "no numerical yield shown here", "-"],
            ]
        )
    blocks = [("p", DETAIL[shown])] if detail else []
    blocks.append(("table", sheet.Table(COLUMNS[shown], rows)))
    return sheet.Section(TITLE[client], blocks, key=KEY if navigation else "")


def with_reboot(document, code, client):
    """Replace only the intended whole section in an independent expected document."""
    assert sum(section.key == KEY for section in document.sections) == 1
    return replace(
        document,
        sections=[
            expected_section(code, client, navigation=True) if section.key == KEY else section
            for section in document.sections
        ],
    )
