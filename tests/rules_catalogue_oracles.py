# SPDX-License-Identifier: GPL-3.0-or-later
"""Declared catalogue fixtures and literal cell oracles, never product presenters."""

from __future__ import annotations

from emerit import score, sheet

# A public-data preparer appends the reviewed, literal shipped row declarations.
SHIPPED_ROWS = (
    (
        "bounty_hunting",
        "<acquisition>, <reinforcement>, <undermining> contre Archon Delaine",
        "<acquisition>, <reinforcement>, <undermining> against Archon Delaine",
        "un RES",
        "a RES",
        "+50 % en <acquisition>, <reinforcement>",
        "+50% for <acquisition>, <reinforcement>",
    ),
    (
        "holoscreen_hacking",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "un port orbital",
        "an orbital port",
        "+50 % en <acquisition>, <undermining>",
        "+50% for <acquisition>, <undermining>",
    ),
    (
        "power_kills",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "rien de particulier",
        "nothing specific",
        "+50 % en <reinforcement>, <undermining>",
        "+50% for <reinforcement>, <undermining>",
    ),
    (
        "retrieve_specific_goods",
        "<acquisition>, <undermining>",
        "<acquisition>, <undermining>",
        "une colonie",
        "a settlement",
        "-",
        "-",
    ),
    (
        "scan_datalinks",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "un mégavaisseau",
        "a megaship",
        "+50 % en <reinforcement>",
        "+50% for <reinforcement>",
    ),
    (
        "sell_high_profit",
        "<acquisition>, <reinforcement>",
        "<acquisition>, <reinforcement>",
        "un marché",
        "a market",
        "+50 % en <acquisition>",
        "+50% for <acquisition>",
    ),
    (
        "sell_mined_resources",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "un anneau ou un gisement de surface, un marché",
        "a ring or a surface deposit, a market",
        "-",
        "-",
    ),
    (
        "sell_rare_goods",
        "<acquisition>, <reinforcement>",
        "<acquisition>, <reinforcement>",
        "un marché",
        "a market",
        "-",
        "-",
    ),
    (
        "transfer_classified_data",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "une colonie",
        "a settlement",
        "+50 % en <undermining>",
        "+50% for <undermining>",
    ),
    (
        "transfer_association_political_data",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "une colonie",
        "a settlement",
        "+50 % en <acquisition>",
        "+50% for <acquisition>",
    ),
    (
        "transfer_research_industrial_data",
        "<acquisition>, <undermining>",
        "<acquisition>, <undermining>",
        "une colonie",
        "a settlement",
        "+50 % en <undermining>",
        "+50% for <undermining>",
    ),
    (
        "transport_power_commodities",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "une station",
        "a station",
        "-",
        "-",
    ),
    (
        "upload_malware",
        "<acquisition>, <undermining>",
        "<acquisition>, <undermining>",
        "une colonie",
        "a settlement",
        "-",
        "-",
    ),
    (
        "aid_humanitarian_missions",
        "<acquisition>, <reinforcement>, <undermining>",
        "<acquisition>, <reinforcement>, <undermining>",
        "une station",
        "a station",
        "-",
        "-",
    ),
    (
        "flood_markets",
        "<acquisition>, <undermining>",
        "<acquisition>, <undermining>",
        "un marché",
        "a market",
        "-",
        "-",
    ),
    (
        "scan_ships_wakes",
        "<acquisition>, <reinforcement>",
        "<acquisition>, <reinforcement>",
        "rien de particulier",
        "nothing specific",
        "+50 % en <reinforcement>",
        "+50% for <reinforcement>",
    ),
    (
        "collect_salvage",
        "<reinforcement>, <undermining>",
        "<reinforcement>, <undermining>",
        "une station",
        "a station",
        "-",
        "-",
    ),
    ("exobiology", "<reinforcement>", "<reinforcement>", "une station", "a station", "-", "-"),
    ("cartography", "<reinforcement>", "<reinforcement>", "une station", "a station", "-", "-"),
    (
        "reboot_missions",
        "<acquisition>, <reinforcement>",
        "<acquisition>, <reinforcement>",
        "une colonie",
        "a settlement",
        "-",
        "-",
    ),
    ("commit_crimes", "<undermining>", "<undermining>", "rien de particulier", "nothing specific", "-", "-"),
    ("kill_hostile_agents", "<undermining>", "<undermining>", "rien de particulier", "nothing specific", "-", "-"),
)
SCORED_KEYS = frozenset(
    {
        "sell_mined_resources",
        "bounty_hunting",
        "power_kills",
        "commit_crimes",
        "holoscreen_hacking",
        "scan_datalinks",
        "scan_ships_wakes",
        "transport_power_commodities",
        "flood_markets",
    }
)
TITLE = {"fr": "Ce qui rapporte des mérites, et où", "en": "What earns merits, and where"}
PARAGRAPH = {
    "fr": (
        "Une activité ne rapporte des mérites que dans les types de cible indiqués. Les"
        " rendements affichés proviennent de la dernière table de l’écran Destinations ; les"
        " valeurs de référence peuvent venir de tes mesures ou du fichier de règles. Les"
        " activités sans rendement chiffré restent présentées pour t’aider à choisir."
    ),
    "en": (
        "An activity earns merits only in the target types shown. The yields shown come from"
        " the latest table on the Destinations screen; reference values may come from your"
        " measurements or the rules file. Activities without a yield estimate are also"
        " listed to help you choose."
    ),
}
COLUMNS = {
    "fr": (
        "Activité",
        "Où elle paie",
        "Ce qu'il faut sur place",
        "Éthos de ta puissance",
        "Mérites/h sur ta table",
        "Mesures et valeurs du fichier de règles",
    ),
    "en": (
        "Activity",
        "Where it earns merits",
        "What you need there",
        "Your power's ethos",
        "Merits/h in your table",
        "Measurements and values from the rules file",
    ),
}
NOTE = {
    "fr": (
        "Les lignes en évidence sont celles qui entrent dans le score aujourd'hui. Les"
        " conditions de lieu (d'où part la marchandise, où se rend la donnée) sont dans"
        " docs/activities.md."
    ),
    "en": (
        "Highlighted rows are the activities currently included in the score. Location"
        " requirements (where commodities come from and where data is handed in) are"
        " described in docs/activities.md."
    ),
}
LEGACY_PARAGRAPH = (
    "Une activité ne paie que dans le type de cible indiqué. Emerit ne chiffre que"
    " celles dont il sait mesurer le rendement chez toi ; les autres sont là pour que le"
    " choix se fasse en connaissance de cause."
)
LEGACY_COLUMNS = (
    "Activité",
    "Où elle paie",
    "Ce qu'il faut sur place",
    "Ton éthos",
    "Mérites/h sur ta table",
    "Ce que tes journaux en disent",
)
RANGES = {
    "bounty_hunting": (1000.4, 1234.5, 1456.6, 3),
    "sell_rare_goods": (2000.4, 2000.4, 2000.4, 1),
    "sell_mined_resources": (2000.1, 2000.2, 2000.3, 2),
}
RANGE_CELLS = {
    "coverage": {
        "fr": {
            "bounty_hunting": "1 000 à 1 457 ; médiane 1 234",
            "sell_rare_goods": "2 000 (1 système)",
            "sell_mined_resources": "2 000 (2 systèmes)",
        },
        "en": {
            "bounty_hunting": "1,000 to 1,457; median 1,234",
            "sell_rare_goods": "2,000 (1 system)",
            "sell_mined_resources": "2,000 (2 systems)",
        },
    },
    "d409": {
        "fr": {
            "bounty_hunting": "1 234 (1 système)",
            "sell_rare_goods": "1 010 à 1 457 ; médiane 1 234",
            "sell_mined_resources": "900 à 1 099 ; médiane 1 000",
        },
        "en": {
            "bounty_hunting": "1,234 (1 system)",
            "sell_rare_goods": "1,010 to 1,457; median 1,234",
            "sell_mined_resources": "900 to 1,099; median 1,000",
        },
    },
}
LEGACY_RANGES = {
    "coverage": {
        "bounty_hunting": "1 000 à 1 457 ; médiane 1 234",
        "sell_rare_goods": "2 000 (1 système(s))",
        "sell_mined_resources": "2 000 (2 système(s))",
    },
    "d409": {
        "bounty_hunting": "1 234 (1 système(s))",
        "sell_rare_goods": "1 010 à 1 457 ; médiane 1 234",
        "sell_mined_resources": "900 à 1 099 ; médiane 1 000",
    },
}
MEASURED = {
    "fr": {
        "sell_mined_resources": "loi recalée sur 1 vente de minerai",
        "bounty_hunting": "1 234,5 cr/mérite en <reinforcement> (1 prime), 2 345,5 cr/mérite en <undermining> (3 primes)",
        "power_kills": (
            "102,125 mérites par kill en <reinforcement> (1 kill), 51,75 mérites par kill en"
            " <undermining> (3 kills, unité normalisée : 73,6123)"
        ),
        "transport_power_commodities": (
            "mérites : 6,84 par unité livrée en <undermining> (250 unités), au niveau sans"
            " pénalité et hors avantage d'escadron"
        ),
        "scan_ships_wakes": "mérites : 1,3 par scan en <reinforcement> (11 tentatives)",
        "scan_datalinks": "mérites : 1,3 par scan en <undermining> (11 tentatives)",
        "holoscreen_hacking": "mérites : 67,2 par écran en <undermining> (11 tentatives)",
        "commit_crimes": "mérites : 13,3 par meurtre en <undermining> (11 tentatives)",
        "cartography": "12 020 cr de valeur brute par mérite (1 remise)",
        "exobiology": "160 700 cr de valeur brute par mérite (3 remises)",
    },
    "en": {
        "sell_mined_resources": "formula fitted to 1 ore sale",
        "bounty_hunting": (
            "1,234.5 cr/merit for <reinforcement> (1 bounty), 2,345.5 cr/merit for <undermining> (3 bounties)"
        ),
        "power_kills": (
            "102.125 merits per kill for <reinforcement> (1 kill), 51.75 merits per kill for"
            " <undermining> (3 kills, normalised unit value: 73.6123)"
        ),
        "transport_power_commodities": (
            "merits: 6.84 per unit delivered for <undermining> (250 units), at the level without"
            " penalties or the squadron advantage"
        ),
        "scan_ships_wakes": "merits: 1.3 per scan for <reinforcement> (11 attempts)",
        "scan_datalinks": "merits: 1.3 per scan for <undermining> (11 attempts)",
        "holoscreen_hacking": "merits: 67.2 per holoscreen for <undermining> (11 attempts)",
        "commit_crimes": "merits: 13.3 per murder for <undermining> (11 attempts)",
        "cartography": "12,020 cr of gross value per merit (1 hand-in)",
        "exobiology": "160,700 cr of gross value per merit (3 hand-ins)",
    },
}
LEGACY_MEASURED = {
    "sell_mined_resources": "loi recalée sur 1 vente(s) de minerai",
    "bounty_hunting": "1 234,5 cr/mérite en <reinforcement> (1 primes), 2 345,5 cr/mérite en <undermining> (3 primes)",
    "power_kills": (
        "102,125 mérites par kill en <reinforcement> (1 kill(s)), 51,75 mérites par kill en"
        " <undermining> (3 kill(s), unité 73,6123 par poids de rang)"
    ),
    "transport_power_commodities": (
        "mérites : 6,84 par unité livrée en <undermining> (250 unité(s)), au niveau sans"
        " pénalité et hors avantage d'escadron"
    ),
    "scan_ships_wakes": "mérites : 1,3 par scan en <reinforcement> (11 tenté(s))",
    "scan_datalinks": "mérites : 1,3 par scan en <undermining> (11 tenté(s))",
    "holoscreen_hacking": "mérites : 67,2 par écran en <undermining> (11 tenté(s))",
    "commit_crimes": "mérites : 13,3 par meurtre en <undermining> (11 tenté(s))",
    "cartography": "12 020 cr de valeur brute par mérite (1 remise(s), chez toi seulement)",
    "exobiology": "160 700 cr de valeur brute par mérite (3 remise(s), chez toi seulement)",
}
OPAQUE_ITEMS = {
    "Opaque Item A.B": (259.6, 6),
    "Échantillon X": (77.125, 18),
    "z ITEM": (12.6, 1),
    "hors top trois": (1.1, 2),
}


def calibration(profile):
    if profile == "none":
        return None
    if profile == "cartography5":
        return score.Calibration(handin_rate_by_kind={"cartography": 5.0})
    if profile == "objects":
        return score.Calibration(handin_per_item={"salvage": OPAQUE_ITEMS.copy()})
    if profile in {"partial", "unmatched"}:
        return score.Calibration(
            action_yield={("holoscreen", "undermining"): (99.0, 4, 1)},
            handin_rate_by_kind={"ship_scan": 5555.5} if profile == "partial" else {},
            handin_kind_samples={"ship_scan": 2} if profile == "partial" else {},
        )
    assert profile == "measured"
    return score.Calibration(
        merits_coefficient=0.5,
        merits_samples=1,
        bounty_rate_by_target={"undermining": 2345.5, "reinforcement": 1234.5},
        bounty_target_samples={"reinforcement": 1, "undermining": 3},
        power_kill_merits={"reinforcement": (102.125, 1), "undermining": (51.75, 3)},
        power_kill_units={"undermining": (73.612345, 2)},
        action_yield={
            ("power_delivery", "undermining"): (6.836, 250, 2),
            ("ship_scan", "reinforcement"): (1.26, 11, 3),
            ("datalink_scan", "undermining"): (1.26, 11, 3),
            ("holoscreen", "undermining"): (67.16, 11, 3),
            ("crime_kill", "undermining"): (13.26, 11, 3),
        },
        handin_rate_by_kind={"cartography": 12019.6, "exobiology": 160700.4},
        handin_kind_samples={"cartography": 1, "exobiology": 3},
    )


def marked(text, client):
    for key in ("acquisition", "reinforcement", "undermining"):
        text = text.replace("<" + key + ">", sheet.marked_term("effect", key, client))
    return text


def measurement_cells(profile, code, *, legacy=False):
    cells = {
        "sell_mined_resources": "loi du fichier de règles" if legacy or code == "fr" else "formula from the rules file",
        "bounty_hunting": "2 604,5 cr/mérite (fichier de règles)"
        if legacy or code == "fr"
        else "2,604.5 cr/merit (rules file)",
    }
    if profile == "measured":
        cells.update(LEGACY_MEASURED if legacy else MEASURED[code])
    elif profile == "objects":
        cells["collect_salvage"] = (
            "opaque item a.b 260, échantillon x 77, z item 13 mérites par objet"
            if legacy
            else ("Mérites par objet : " if code == "fr" else "Merits per item: ")
            + "Opaque Item A.B 260, Échantillon X 77, z ITEM 13"
        )
    elif profile == "cartography5":
        cells["cartography"] = (
            "5 cr de valeur brute par mérite (0 remise(s), chez toi seulement)"
            if legacy
            else (
                "5 cr de valeur brute par mérite (0 remise)"
                if code == "fr"
                else "5 cr of gross value per merit (0 hand-ins)"
            )
        )
    elif profile == "partial":
        cells["holoscreen_hacking"] = (
            "mérites : 99,0 par écran en <undermining> (4 tenté(s))"
            if legacy
            else (
                "mérites : 99,0 par écran en <undermining> (4 tentatives)"
                if code == "fr"
                else "merits: 99.0 per holoscreen for <undermining> (4 attempts)"
            )
        )
        cells["scan_ships_wakes"] = (
            "5 556 cr de données par mérite (2 remise(s), chez toi seulement)"
            if legacy
            else (
                "5 556 cr de données par mérite (2 remises)"
                if code == "fr"
                else "5,556 cr of data value per merit (2 hand-ins)"
            )
        )
    elif profile == "unmatched":
        cells["holoscreen_hacking"] = (
            "mérites : 99,0 par écran en <undermining> (4 tenté(s))"
            if legacy
            else (
                "mérites : 99,0 par écran en <undermining> (4 tentatives)"
                if code == "fr"
                else "merits: 99.0 per holoscreen for <undermining> (4 attempts)"
            )
        )
    return cells


def expected_catalogue(code, client, *, profile="none", ranges="none", navigation=True, legacy=False):
    """Read declared row/cell matrices; no activity/target/ethos/rate presenter."""
    measurements = measurement_cells(profile, code, legacy=legacy)
    range_cells = {} if ranges == "none" else (LEGACY_RANGES[ranges] if legacy else RANGE_CELLS[ranges][code])
    rows = []
    for key, targets_fr, targets_en, needs_fr, needs_en, ethos_fr, ethos_en in SHIPPED_ROWS:
        shown_fr = legacy or code == "fr"
        rows.append(
            [
                sheet.marked_term("activity", key, client),
                marked(targets_fr if shown_fr else targets_en, client),
                needs_fr if shown_fr else needs_en,
                marked(ethos_fr if shown_fr else ethos_en, client),
                range_cells.get(key, "-"),
                marked(
                    measurements.get(
                        key,
                        "pas encore mesurée"
                        if legacy
                        else ("aucune mesure présentée ici" if code == "fr" else "no measurement shown here"),
                    ),
                    client,
                ),
            ]
        )
    return expected_rows(
        rows,
        code,
        navigation=navigation,
        legacy=legacy,
        highlight=frozenset(index for index, row in enumerate(SHIPPED_ROWS) if row[0] in SCORED_KEYS),
    )


def expected_rows(rows, code, *, navigation=True, legacy=False, highlight=frozenset()):
    return sheet.Section(
        TITLE["fr" if legacy else code],
        [
            ("p", LEGACY_PARAGRAPH if legacy else PARAGRAPH[code]),
            ("table", sheet.Table(LEGACY_COLUMNS if legacy else COLUMNS[code], rows, highlight=highlight)),
            ("note", NOTE["fr" if legacy else code]),
        ],
        key="rules-catalogue" if navigation else "",
    )
