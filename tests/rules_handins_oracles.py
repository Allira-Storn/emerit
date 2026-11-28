# SPDX-License-Identifier: GPL-3.0-or-later
"""Declared pure inputs and complete hand-in blocks; no product presenter or formatter."""

from __future__ import annotations

from emerit import score, sheet

OPAQUE_KIND = "  É.KIND 1 234 A.B & <Type>  "
OPAQUE_SYSTEM = "  S.YSTÈME 1 234 & <Nom>  "
NAMES = {102: OPAQUE_SYSTEM, 101: "", 104: "Excluded fourth system", 201: "Données cartographiques"}
TITLE = {
    "fr": "Où rendre ce que tu rapportes",
    "en": "Where to hand in what you bring back",
}
PARAGRAPH = {
    "fr": (
        "Ce tableau compare la valeur remise en crédits par mérite à partir des remises retenues ayant rapporté"
        " des mérites. Pour chaque genre, il présente le taux global puis jusqu’à trois systèmes disposant de"
        " mesures, du taux le plus bas au plus haut."
    ),
    "en": (
        "This table compares the credit value handed in per merit, using the included hand-ins that earned"
        " merits. For each type, it shows the overall rate followed by up to three systems with measurements,"
        " from the lowest rate to the highest."
    ),
}
COLUMNS = {
    "fr": ("Remise", "Où", "Crédits par mérite", "Mesuré sur"),
    "en": ("Hand-in", "Where", "Credits per merit", "Based on"),
}
NOTE = {
    "fr": (
        "Un taux plus bas signifie qu’un mérite correspond à moins de valeur remise dans ces mesures. Ces taux"
        " décrivent les remises mesurées ; ils ne garantissent pas les mérites de ta prochaine remise."
    ),
    "en": (
        "A lower rate means less value handed in per merit in these measurements. These rates describe the"
        " hand-ins measured; they do not guarantee the merits from your next hand-in."
    ),
}
LEGACY_PARAGRAPH = PARAGRAPH["fr"]
LEGACY_NOTE = "Moins de crédits par mérite vaut mieux : c'est ce que coûte un mérite en valeur de données rendues."
LEGACY_COLUMNS = ("Remise", "Où", "Ce qu'elle paie", "Mesuré sur")
ROWS = {
    "coverage": {
        "fr": (
            (OPAQUE_KIND, "toutes remises retenues confondues", "2 cr/mérite", "0 remise"),
            ("Données cartographiques", "toutes remises retenues confondues", "10 cr/mérite", "12 345 remises"),
            ("", OPAQUE_SYSTEM, "10 cr/mérite", "1 remise"),
            ("", "", "10 cr/mérite", "0 remise"),
            ("", "103", "10 cr/mérite", "12 345 remises"),
            ("Échantillons biologiques", "toutes remises retenues confondues", "1 234 568 cr/mérite", "1 remise"),
            ("Sauvetage rendu au contact", "toutes remises retenues confondues", "2 cr/mérite", "2 remises"),
            ("", "Données cartographiques", "0 cr/mérite", "0 remise"),
        ),
        "en": (
            (OPAQUE_KIND, "all included hand-ins", "2 cr/merit", "0 hand-ins"),
            ("Exploration data", "all included hand-ins", "10 cr/merit", "12,345 hand-ins"),
            ("", OPAQUE_SYSTEM, "10 cr/merit", "1 hand-in"),
            ("", "", "10 cr/merit", "0 hand-ins"),
            ("", "103", "10 cr/merit", "12,345 hand-ins"),
            ("Biological samples", "all included hand-ins", "1,234,568 cr/merit", "1 hand-in"),
            ("Salvage handed in to a contact", "all included hand-ins", "2 cr/merit", "2 hand-ins"),
            ("", "Données cartographiques", "0 cr/merit", "0 hand-ins"),
        ),
    },
    "numeric": {
        "fr": (
            ("A none", "toutes remises retenues confondues", "- cr/mérite", "0 remise"),
            ("B negative zero", "toutes remises retenues confondues", "-0 cr/mérite", "1 remise"),
            ("C tie down", "toutes remises retenues confondues", "2 cr/mérite", "2 remises"),
            ("D tie up", "toutes remises retenues confondues", "4 cr/mérite", "12 345 remises"),
            ("E grouped negative", "toutes remises retenues confondues", "-1 234 568 cr/mérite", "0 remise"),
            ("F zero", "toutes remises retenues confondues", "0 cr/mérite", "0 remise"),
        ),
        "en": (
            ("A none", "all included hand-ins", "- cr/merit", "0 hand-ins"),
            ("B negative zero", "all included hand-ins", "-0 cr/merit", "1 hand-in"),
            ("C tie down", "all included hand-ins", "2 cr/merit", "2 hand-ins"),
            ("D tie up", "all included hand-ins", "4 cr/merit", "12,345 hand-ins"),
            ("E grouped negative", "all included hand-ins", "-1,234,568 cr/merit", "0 hand-ins"),
            ("F zero", "all included hand-ins", "0 cr/merit", "0 hand-ins"),
        ),
    },
    "zero": {
        "fr": (("Données cartographiques", "toutes remises retenues confondues", "0 cr/mérite", "0 remise"),),
        "en": (("Exploration data", "all included hand-ins", "0 cr/merit", "0 hand-ins"),),
    },
    "fallback": {
        "fr": (
            ("Données cartographiques", "toutes remises retenues confondues", "0 cr/mérite", "0 remise"),
            ("", "8", "1 cr/mérite", "0 remise"),
            ("", "7", "2 cr/mérite", "0 remise"),
        ),
        "en": (
            ("Exploration data", "all included hand-ins", "0 cr/merit", "0 hand-ins"),
            ("", "8", "1 cr/merit", "0 hand-ins"),
            ("", "7", "2 cr/merit", "0 hand-ins"),
        ),
    },
    "measured": {
        "fr": (
            ("Données cartographiques", "toutes remises retenues confondues", "12 020 cr/mérite", "1 remise"),
            ("Échantillons biologiques", "toutes remises retenues confondues", "160 700 cr/mérite", "3 remises"),
        ),
        "en": (
            ("Exploration data", "all included hand-ins", "12,020 cr/merit", "1 hand-in"),
            ("Biological samples", "all included hand-ins", "160,700 cr/merit", "3 hand-ins"),
        ),
    },
    "cartography5": {
        "fr": (("Données cartographiques", "toutes remises retenues confondues", "5 cr/mérite", "0 remise"),),
        "en": (("Exploration data", "all included hand-ins", "5 cr/merit", "0 hand-ins"),),
    },
}
LEGACY_ROWS = {
    "coverage": (
        (OPAQUE_KIND, "toutes remises confondues", "2 cr/mérite", "0 remise(s)"),
        ("Données cartographiques", "toutes remises confondues", "10 cr/mérite", "12345 remise(s)"),
        ("", OPAQUE_SYSTEM, "10 cr/mérite", "1 remise(s)"),
        ("", "", "10 cr/mérite", "0 remise(s)"),
        ("", "103", "10 cr/mérite", "12345 remise(s)"),
        ("Échantillons biologiques", "toutes remises confondues", "1 234 568 cr/mérite", "1 remise(s)"),
        ("Sauvetage rendu au contact", "toutes remises confondues", "2 cr/mérite", "2 remise(s)"),
        ("", "Données cartographiques", "0 cr/mérite", "0 remise(s)"),
    ),
    "numeric": (
        ("A none", "toutes remises confondues", "- cr/mérite", "0 remise(s)"),
        ("B negative zero", "toutes remises confondues", "-0 cr/mérite", "1 remise(s)"),
        ("C tie down", "toutes remises confondues", "2 cr/mérite", "2 remise(s)"),
        ("D tie up", "toutes remises confondues", "4 cr/mérite", "12345 remise(s)"),
        ("E grouped negative", "toutes remises confondues", "-1 234 568 cr/mérite", "0 remise(s)"),
        ("F zero", "toutes remises confondues", "0 cr/mérite", "0 remise(s)"),
    ),
    "zero": (("Données cartographiques", "toutes remises confondues", "0 cr/mérite", "0 remise(s)"),),
    "measured": (
        ("Données cartographiques", "toutes remises confondues", "12 020 cr/mérite", "1 remise(s)"),
        ("Échantillons biologiques", "toutes remises confondues", "160 700 cr/mérite", "3 remise(s)"),
    ),
}


def calibration(profile):
    """Declare pure display inputs, not observed or reconstructed game payments."""
    if profile == "coverage":
        return score.Calibration(
            handin_rate_by_kind={"salvage": 2.5, "exobiology": 1234567.6, "cartography": 10.4, OPAQUE_KIND: 1.5},
            handin_kind_samples={"cartography": 12345, "exobiology": 1, "salvage": 2},
            handin_rates={"cartography": {104: 10.4, 102: 10.1, 101: 10.1, 103: 10.3}, "salvage": {201: 0.0}},
            handin_samples={"cartography": {104: 9, 102: 1, 101: 0, 103: 12345}},
        )
    if profile == "numeric":
        return score.Calibration(
            handin_rate_by_kind={
                "F zero": 0.0,
                "E grouped negative": -1234567.6,
                "D tie up": 3.5,
                "C tie down": 2.5,
                "B negative zero": -0.4,
                "A none": None,
            },
            handin_kind_samples={"A none": 0, "B negative zero": 1, "C tie down": 2, "D tie up": 12345},
        )
    if profile in {"zero", "fallback"}:
        return score.Calibration(
            handin_rate_by_kind={"cartography": 0.0},
            handin_rates={"cartography": {7: 2.0, 8: 1.0}} if profile == "fallback" else {},
        )
    raise AssertionError(f"Undeclared pure hand-in fixture: {profile}")


def expected_section(code, *, profile="coverage", key="", legacy=False):
    """Assemble the declared whole Section without translating or formatting cells."""
    rows = LEGACY_ROWS[profile] if legacy else ROWS[profile][code]
    return sheet.Section(
        TITLE["fr"] if legacy else TITLE[code],
        [
            ("p", LEGACY_PARAGRAPH if legacy else PARAGRAPH[code]),
            ("table", sheet.Table(LEGACY_COLUMNS if legacy else COLUMNS[code], [list(row) for row in rows])),
            ("note", LEGACY_NOTE if legacy else NOTE[code]),
        ],
        key=key,
    )
