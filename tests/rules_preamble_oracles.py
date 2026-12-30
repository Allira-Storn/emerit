# SPDX-License-Identifier: GPL-3.0-or-later
"""Literal preamble contracts; no presenter, translation lookup or conversion."""

from __future__ import annotations

from dataclasses import replace

from emerit.sheet import Fact

OPAQUE_POWER = "  É.M.PIRE d'Exemple & <Nom>  "
TEXT = {
    "fr": {
        "title": "Règles des mérites",
        "power_label": "Ta puissance",
        "power_absent": "non renseignée",
        "pledge_label": "Changement de puissance",
        "pledge": "Le délai initial est de 3 jours, puis de 7 jours par changement. Vérifie en jeu.",
        "scale_label": "Mérites et points de contrôle",
        "scale": (
            "Les mérites sont tes gains personnels. Les points de contrôle contribuent à l’effort de ta puissance"
            " dans un système ; la conversion dépend de l’activité, de la cible et des bonus. Certains gains de"
            " mérites n’ajoutent aucun point."
        ),
        "source_label": "Références générales",
        "source": "fil « Powerplay 2.0 Activities » des forums Frontier et carte de référence d'Ian Doncaster",
    },
    "en": {
        "title": "Merit rules",
        "power_label": "Your power",
        "power_absent": "not specified",
        "pledge_label": "Changing powers",
        "pledge": "The initial cooldown is 3 days. It then lasts 7 days for each change. Check the timer in game.",
        "scale_label": "Merits and control points",
        "scale": (
            "Merits are your personal rewards. Control points contribute to your power's efforts in a system;"
            " the conversion depends on the activity, target and bonuses. Some merit gains add no control points."
        ),
        "source_label": "General references",
        "source": ("the “Powerplay 2.0 Activities” thread on the Frontier forums and Ian Doncaster's reference card"),
    },
}
LEGACY = {
    "title": "Règles des mérites",
    "power_label": "Ta puissance",
    "power_absent": "non renseignée",
    "scale_label": "Échelle",
    "scale": "les mérites valent environ 4 fois les points de contrôle d'une action (6 fois à l'exploration)",
    "source_label": "Source",
    "source": "fil « Powerplay 2.0 Activities » des forums Frontier et carte de référence d'Ian Doncaster",
}


def expected_preamble(code, power, *, legacy=False):
    """Return the declared name, empty status and all ordered facts."""
    text = LEGACY if legacy else TEXT[code]
    return (
        text["title"],
        "",
        [
            Fact("power", text["power_label"], power or text["power_absent"]),
            *([] if legacy else [Fact("pledge", text["pledge_label"], text["pledge"])]),
            Fact("scale", text["scale_label"], text["scale"]),
            Fact("source", text["source_label"], text["source"]),
        ],
    )


def with_preamble(document, code, power, *, legacy=False):
    """Replace only the preamble of an independently expected whole document."""
    name, status, facts = expected_preamble(code, power, legacy=legacy)
    return replace(document, name=name, status=status, facts=facts)
