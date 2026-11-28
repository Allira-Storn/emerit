# SPDX-License-Identifier: GPL-3.0-or-later
"""Declared modifier matrices and pure inputs, independent of activity presenters."""

from __future__ import annotations

from dataclasses import replace

from emerit import sheet
from emerit.rules import Activity, load_rules

OPAQUE_POWER = "  É.M.PIRE d'Exemple & <Nom>  "
OPAQUE_OTHER = "A.B OTHER & <Other>"
POWERS = [None, "", "Arissa Lavigny-Duval", "Li Yong-Rui", OPAQUE_POWER]
FOCUS = {
    "fr": {
        None: "⌖ cible Powerplay de ta puissance",
        "": "⌖ cible Powerplay de ta puissance",
        "Arissa Lavigny-Duval": "⌖ cible Powerplay d'Arissa Lavigny-Duval",
        "A. Lavigny-Duval": "⌖ cible Powerplay d'Arissa Lavigny-Duval",
        "Li Yong-Rui": "⌖ cible Powerplay de Li Yong-Rui",
        OPAQUE_POWER: "⌖ cible Powerplay de " + OPAQUE_POWER,
    },
    "en": {
        None: "⌖ Powerplay target of your power",
        "": "⌖ Powerplay target of your power",
        "Arissa Lavigny-Duval": "⌖ Powerplay target of Arissa Lavigny-Duval",
        "A. Lavigny-Duval": "⌖ Powerplay target of Arissa Lavigny-Duval",
        "Li Yong-Rui": "⌖ Powerplay target of Li Yong-Rui",
        OPAQUE_POWER: "⌖ Powerplay target of " + OPAQUE_POWER,
    },
}
TITLE = {
    "fr": "Ce qui multiplie les mérites d'une action",
    "en": "What multiplies the merits earned by an action",
}
COLUMNS = {
    "fr": ("Modificateur", "Où", "Valeur", "Emerit le compte ?"),
    "en": ("Modifier", "Where", "Value", "Does Emerit apply it?"),
}
ROWS = {
    "fr": (
        ("Éthos de ta puissance", "selon l’activité et l’effet", "×{ethos}", "oui"),
        ("Vulnérabilité de la puissance visée", "{E}", "×{vulnerability}", "oui, activité par activité"),
        ("Bonus général de déstabilisation", "{E}", "{bonus_u}", "oui"),
        ("Bonus de la {focus} ({FE})", "{E}", "{bonus_f}", "{focus_rule}"),
        ("Malus général de renforcement", "{R}", "{bonus_r}", "oui, valeur du fichier de règles"),
        (
            "{ssp}",
            "{penalty_where}",
            "{minimum_ssp}",
            "oui, sur le minage et les primes non mesurées ; sans objet ailleurs",
        ),
        (
            "{bfp}",
            "{penalty_where}",
            "{minimum_bfp}",
            "oui, sur le minage et les primes non mesurées ; sans objet ailleurs",
        ),
        ("Rang du système ({FORT}, {STRONG})", "{E}", "~−30 %, non documenté", "non"),
        ("Résistance après une déstabilisation récente", "{R}", "−20 % à +30 %", "non, effets non isolés"),
        ("Défense d'urgence", "{R}", "+35 %", "non, effets non isolés"),
        ("Sur-renforcement", "{R}", "−20 %", "non, effets non isolés"),
        (
            "{CARRIER}",
            "{E}",
            "−100 % sauf {carrier_proof}",
            "oui, activité par activité (celui de ta puissance ne gêne pas ton renforcement)",
        ),
        (
            "Avantages d'escadron",
            "principal partout, de faction dans ses systèmes (fragments là où l'on extrait, mérites là où on les gagne)",
            "+20 % fragments, +10 % mérites",
            "oui, si déclarés, période par période",
        ),
    ),
    "en": (
        ("Your power's ethos", "depending on the activity and effect", "×{ethos}", "yes"),
        ("Target power's vulnerability", "{E}", "×{vulnerability}", "yes, by activity"),
        ("General undermining bonus", "{E}", "{bonus_u}", "yes"),
        ("Bonus for {focus} ({FE})", "{E}", "{bonus_f}", "{focus_rule}"),
        ("General reinforcement penalty", "{R}", "{bonus_r}", "yes, value from the rules file"),
        (
            "{ssp}",
            "{penalty_where}",
            "{minimum_ssp}",
            "yes, for mining and bounties without measurements; not applicable elsewhere",
        ),
        (
            "{bfp}",
            "{penalty_where}",
            "{minimum_bfp}",
            "yes, for mining and bounties without measurements; not applicable elsewhere",
        ),
        ("System rank ({FORT}, {STRONG})", "{E}", "~−30%, undocumented", "no"),
        ("Resistance after recent undermining", "{R}", "−20% to +30%", "no; effects not isolated"),
        ("Emergency defence", "{R}", "+35%", "no; effects not isolated"),
        ("Over-reinforcement", "{R}", "−20%", "no; effects not isolated"),
        (
            "{CARRIER}",
            "{E}",
            "−100% except for {carrier_proof}",
            "yes, by activity (your power's carrier does not hinder your reinforcement)",
        ),
        (
            "Squadron advantages",
            "main advantage everywhere, faction advantage in its systems (fragments where you extract them, merits where you earn them)",
            "+20% fragments, +10% merits",
            "yes, if declared for each period",
        ),
    ),
}
NOTE = {
    "fr": (
        "Les effets marqués « non » restent à mesurer séparément. Les pénalités SSP et BFP ont été"
        " mesurées sur des ventes de minerai et des dons de crédits en {0}. Emerit les applique au"
        " minage et aux primes calculées au taux du fichier de règles, selon les effets définis dans ce"
        " fichier. Les gains mesurés par action incluent déjà les conditions du lieu. Dans un système"
        " attaqué, les remises cartographiques et biologiques ont rapporté environ {1} fois leur taux"
        " ordinaire. Cette comparaison ne distingue pas les trois modificateurs de {2}."
    ),
    "en": (
        "The individual effects marked “no” still need to be measured. SSP and BFP penalties were"
        " measured on ore sales and credit donations during {0}. Emerit applies them to mining and to"
        " bounties scored at the rate in the rules file, for the effects specified there. Measured"
        " per-action rewards already include local conditions. In one system under attack, exploration"
        " data and biological samples earned about {1} times the usual rate. The comparison cannot"
        " isolate the three {2} modifiers."
    ),
}
FOCUS_RULE = {
    "fr": {
        False: "oui, les jours cochés ou confirmés (jour du jeu depuis {0} UTC, heure à confirmer) ; hors des points de déstabilisation ; les compteurs proposent les jours qu'ils montrent",
        True: "oui, les jours cochés ou confirmés (jour du jeu depuis {0} UTC) ; hors des points de déstabilisation ; les compteurs proposent les jours qu'ils montrent",
    },
    "en": {
        False: "yes, on ticked or confirmed days (the game day starts at {0} UTC, time to be confirmed); not applied to undermining points; the counters suggest the days they show",
        True: "yes, on ticked or confirmed days (the game day starts at {0} UTC); not applied to undermining points; the counters suggest the days they show",
    },
}
PENALTY_NAMES = {
    "fr": {"ssp": "pénalité de force du système (SSP)", "bfp": "pénalité au-delà de la ligne de front (BFP)"},
    "en": {"ssp": "System Strength Penalty (SSP)", "bfp": "Beyond Frontline Penalty (BFP)"},
}
VALUES = {
    "shipped": {
        "fr": ("1,5", "1,5", "+15%", "+25%", "-35%", "jusqu'à ×0,62", "jusqu'à ×0,5"),
        "en": ("1.5", "1.5", "+15%", "+25%", "-35%", "down to ×0.62", "down to ×0.5"),
    },
    "numbers": {
        "fr": ("1,23457", "1,23457e+07", "-0%", "+12%", "-38%", "jusqu'à ×0", "non chiffrée"),
        "en": ("1.23457", "1.23457e+07", "-0%", "+12%", "-38%", "down to ×0", "not quantified"),
    },
    "tiny": {
        "fr": ("1,23457e-05", "-1,23457e+07", "+0%", "+1%", "-0%", "jusqu'à ×0,123457", "jusqu'à ×-0"),
        "en": ("1.23457e-05", "-1.23457e+07", "+0%", "+1%", "-0%", "down to ×0.123457", "down to ×-0"),
    },
    "empty": {
        "fr": ("1", "-0", "+0%", "+0%", "+0%", "non chiffrée", "non chiffrée"),
        "en": ("1", "-0", "+0%", "+0%", "+0%", "not quantified", "not quantified"),
    },
}
FOCUS_SPEC = {
    "shipped": ("00:00", False),
    "numbers": ("07:30", True),
    "tiny": ("07:30", False),
    "empty": ("00:00", False),
}


def profile_rules(profile):
    """Declare pure rule inputs; no calibration, future corpus or presenter output."""
    rules = load_rules()
    if profile == "shipped":
        return rules
    if profile == "numbers":
        return replace(
            rules,
            ethos_multiplier=1.23456789,
            vulnerability_multiplier=12345678.9,
            bonuses={"*": {"undermining": -0.0001, "focused_undermining": 0.125, "reinforcement": -0.375}},
            focus=replace(rules.focus, change_hour_utc=7.5, change_hour_confirmed=True),
            score=replace(
                rules.score,
                penalties={"ssp": {"other": 1.2, "minimum": 0.0}, "bfp": {}},
                penalties_effects=("reinforcement", "undermining", "acquisition"),
            ),
            activities={
                "one": Activity(
                    key="bounty_hunting",
                    targets=("undermining",),
                    undermining_against=(OPAQUE_POWER,),
                    stronghold_carrier="works",
                )
            },
        )
    if profile == "tiny":
        return replace(
            rules,
            ethos_multiplier=0.0000123456789,
            vulnerability_multiplier=-12345678.9,
            bonuses={"*": {"undermining": 0.0049, "focused_undermining": 0.0051, "reinforcement": -0.0049}},
            focus=replace(rules.focus, change_hour_utc=7.5, change_hour_confirmed=False),
            score=replace(
                rules.score,
                penalties={"ssp": {"other": 2.0, "minimum": 0.123456789}, "bfp": {"other": 3.4, "minimum": -0.0}},
                penalties_effects=(None, "reinforcement"),
            ),
            activities={
                "z": Activity(
                    key="power_kills",
                    targets=("undermining",),
                    undermining_against=(OPAQUE_OTHER,),
                    stronghold_carrier="works",
                ),
                "ignored": Activity(key="scan_ships_wakes", stronghold_carrier="blocks"),
                "a": Activity(
                    key="bounty_hunting",
                    targets=("acquisition",),
                    undermining_against=(OPAQUE_POWER, OPAQUE_OTHER),
                    stronghold_carrier="works",
                ),
                "m": Activity(key="holoscreen_hacking", stronghold_carrier="works"),
            },
        )
    assert profile == "empty"
    return replace(
        rules,
        ethos_multiplier=1.0,
        vulnerability_multiplier=-0.0,
        bonuses={},
        activities={},
        score=replace(rules.score, penalties={}, penalties_effects=()),
    )


def carrier_expected(code, client, profile="shipped", *, legacy=False):
    """Fill only canonical marked terms into the declared exception lists."""
    bounty = sheet.marked_term("activity", "bounty_hunting", client, inline=True)
    holo = sheet.marked_term("activity", "holoscreen_hacking", client, inline=True)
    kills = sheet.marked_term("activity", "power_kills", client, inline=True)
    if profile == "empty":
        return "rien" if legacy or code == "fr" else "nothing"
    if profile == "numbers":
        return bounty
    if profile == "tiny":
        suffix = (
            " (contre " + OPAQUE_POWER + ", " + OPAQUE_OTHER + " seulement)"
            if legacy or code == "fr"
            else " (against " + OPAQUE_POWER + ", " + OPAQUE_OTHER + " only)"
        )
        return kills + ", " + bounty + suffix + (" et " if legacy or code == "fr" else " and ") + holo
    assert profile == "shipped"
    suffix = " (contre Archon Delaine seulement)" if legacy or code == "fr" else " (against Archon Delaine only)"
    return bounty + suffix + ", " + holo + (" et " if legacy or code == "fr" else " and ") + kills


def expected_section(code, client, *, power="Arissa Lavigny-Duval", profile="shipped", navigation=True, legacy=False):
    """Assemble thirteen fully declared rows without a product rule/format helper."""
    shown = "fr" if legacy else code
    ethos, vulnerability, bonus_u, bonus_f, bonus_r, minimum_ssp, minimum_bfp = VALUES[profile][shown]
    if power in (None, ""):
        bonus_u = bonus_f = bonus_r = "+0%"
    if shown == "fr" and not legacy:
        bonus_u, bonus_f, bonus_r = (value.replace("%", " %") for value in (bonus_u, bonus_f, bonus_r))
    E = sheet.marked_term("effect", "undermining", client)
    R = sheet.marked_term("effect", "reinforcement", client)
    if profile == "numbers":
        penalty_where = R + ", " + E + ", " + sheet.marked_term("effect", "acquisition", client)
    elif profile == "tiny":
        penalty_where = ("cible inconnue" if legacy or code == "fr" else "unknown target") + ", " + R
    elif profile == "empty":
        penalty_where = "nulle part" if legacy or code == "fr" else "nowhere"
    else:
        penalty_where = E
    clock, confirmed = FOCUS_SPEC[profile]
    names = PENALTY_NAMES[client].copy()
    if legacy and client == "fr":
        names = {"ssp": "Pénalité de force du système (SSP)", "bfp": "Pénalité au-delà de la ligne de front (BFP)"}
    if legacy:
        minimum_ssp, minimum_bfp = VALUES[profile]["fr"][5:]
    values = dict(
        ethos=ethos,
        vulnerability=vulnerability,
        bonus_u=bonus_u,
        bonus_f=bonus_f,
        bonus_r=bonus_r,
        minimum_ssp=minimum_ssp,
        minimum_bfp=minimum_bfp,
        ssp=names["ssp"],
        bfp=names["bfp"],
        focus=FOCUS[shown][power],
        focus_rule=FOCUS_RULE[shown][confirmed].format(clock),
        E=E,
        R=R,
        FE=sheet.marked_term("effect", "focused_undermining", client),
        FORT=sheet.marked_term("pp_state", "Fortified", client),
        STRONG=sheet.marked_term("pp_state", "Stronghold", client),
        CARRIER=sheet.marked_term("item", "stronghold_carrier", client),
        penalty_where=penalty_where,
        carrier_proof=carrier_expected(code, client, profile, legacy=legacy),
    )
    rows = [[cell.format_map(values) for cell in row] for row in ROWS[shown]]
    if legacy:
        rows[0][1] = "partout"
        rows[4][3] = "oui, jamais mesuré"
        for index in (8, 9, 10):
            rows[index][3] = "non, mais vues ensemble"
    return sheet.Section(
        TITLE[shown],
        [
            ("table", sheet.Table(COLUMNS[shown], rows)),
            ("note", NOTE[shown].format(E, "1,72" if shown == "fr" else "1.72", R)),
        ],
        key="rules-modifiers" if navigation else "",
    )
