# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Catalogue statique : marchandises minables, codage des signaux RES, noms des carriers forteresses.

Les symboles de marchandises sont ceux d'EDDN et des journaux, normalisés en minuscules sans préfixe
`$` ni suffixe `_name;`. La liste sert de filtre de rétention par défaut pour les marchés EDDN ;
elle est volontairement large (laser, core et sous-surface) et reste configurable.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from emerit import terms

MINEABLE_COMMODITIES: frozenset[str] = frozenset(
    {
        # métaux et minéraux laser
        "platinum",
        "painite",
        "osmium",
        "palladium",
        "gold",
        "silver",
        "praseodymium",
        "samarium",
        "bertrandite",
        "indite",
        "gallite",
        "lepidolite",
        "rutile",
        "bauxite",
        "uraninite",
        "coltan",
        "cobalt",
        "lithiumhydroxide",
        "methanolmonohydratecrystals",
        "methaneclathrate",
        "hydrogenperoxide",
        "liquidoxygen",
        "water",
        "jadeite",
        "moissanite",
        "pyrophyllite",
        "goslarite",
        "cryolite",
        "taaffeite",
        "bismuth",
        "haematite",
        # minage planétaire (Rhino, mise à jour 4.4.1.0 du 2 septembre 2026)
        "bastnasite",
        "deuterium",
        "helium3",
        "helium",
        "iridium",
        "ruby",
        "sapphire",
        "thortveitite",
        "periclasedunite",
        "quartzpyroxenite",
        "magnesite",
        "olivine",
        "diamond",
        "tantalum",
        "thorium",
        "uranium",
        "titanium",
        "lithium",
        "copper",
        # core et sous-surface
        "bromellite",
        "lowtemperaturediamond",
        "opal",
        "tritium",
        "alexandrite",
        "benitoite",
        "grandidierite",
        "monazite",
        "musgravite",
        "rhodplumsite",
        "serendibite",
    }
)

# Identifiants de scénario écrits par le jeu dans FSSSignalDiscovered.SignalName, indépendants de la langue.
# Vérifiés sur les journaux du 14 septembre 2026 : 14 = site simple, 77 = [Pauvre], 78 = [Riche], 79 = [Danger].
# Outils de coupe du minage : fragment du nom interne du module -> famille des règles. La salve du Type-11
# (`hpt_miningtoolv2_fixed_large`) est un outil à part, pas un laser : les débits ne se comparent qu'entre
# sessions du même outillage.
MINING_TOOL_FAMILIES: tuple[tuple[str, str], ...] = (
    ("miningtoolv2", "miningtoolv2"),
    ("mininglaser", "laser"),
    ("abrblstr", "abrasion"),
    ("subsurfdispmisle", "subsurface"),
    ("seismchrgwarhd", "seismic"),
)
MINING_TOOL_SIZES: frozenset[str] = frozenset({"small", "medium", "large", "huge"})


def mining_tool_counts(items: Iterable[str | None]) -> tuple[tuple[str, int], ...]:
    """Count actual cutting mounts, retaining each family and size."""
    counts: dict[str, int] = {}
    for item in items:
        name = (item or "").lower()
        family = next((f for token, f in MINING_TOOL_FAMILIES if token in name), None)
        if family is not None:
            size = next((s for s in name.split("_") if s in MINING_TOOL_SIZES), "")
            key = f"{family}_{size}" if size else family
            counts[key] = counts.get(key, 0) + 1
    return tuple(sorted(counts.items()))


def mining_tool_signature(items: Iterable[str | None]) -> str:
    """Outillage de coupe d'un Loadout, trié et normalisé : « miningtoolv2_large », « laser_medium+abrasion_small ».

    Les modules qui ne coupent pas (raffinerie, contrôleurs de limpets, armes) ne comptent pas : ils
    changent la logistique, pas ce que le tir arrache au caillou.
    """
    return "+".join(key for key, _count in mining_tool_counts(items))


# Full ship names follow Ship_Localised in LoadGame, ShipyardSwap and ShipTargeted. Narrow columns use the short
# form. Hull proper names are shared by the two clients.
SHIP_NAMES: dict[str, tuple[str, str]] = {
    "adder": ("Adder", "Adder"),
    "anaconda": ("Anaconda", "Anaconda"),
    "anacondamkii": ("Anaconda Mk II", "Anaconda Mk II"),
    "asp": ("Asp Explorer", "Asp Explorer"),
    "asp_scout": ("Asp Scout", "Asp Scout"),
    "belugaliner": ("Beluga Liner", "Beluga Liner"),
    "cobramkiii": ("Cobra Mk III", "Cobra Mk III"),
    "cobramkiv": ("Cobra Mk IV", "Cobra Mk IV"),
    "cobramkv": ("Cobra Mk V", "Cobra Mk V"),
    "corsair": ("Corsair", "Corsair"),
    "cutter": ("Imperial Cutter", "Imperial Cutter"),
    "diamondback": ("Diamondback Scout", "Diamondback Scout"),
    "diamondbackxl": ("Diamondback Explorer", "Diamondback Explorer"),
    "dolphin": ("Dolphin", "Dolphin"),
    "eagle": ("Eagle", "Eagle"),
    "empire_courier": ("Imperial Courier", "Imperial Courier"),
    "empire_eagle": ("Imperial Eagle", "Imperial Eagle"),
    "empire_trader": ("Imperial Clipper", "Imperial Clipper"),
    "explorer_nx": ("Caspian Explorer", "Caspian"),
    "federation_corvette": ("Federal Corvette", "Federal Corvette"),
    "federation_dropship": ("Federal Dropship", "Federal Dropship"),
    "federation_dropship_mkii": ("Federal Assault Ship", "Federal Assault Ship"),
    "federation_gunship": ("Federal Gunship", "Federal Gunship"),
    "ferdelance": ("Fer-de-Lance", "Fer-de-Lance"),
    "hauler": ("Hauler", "Hauler"),
    "independant_trader": ("Keelback", "Keelback"),
    "krait_light": ("Krait Phantom", "Krait Phantom"),
    "krait_mkii": ("Krait Mk II", "Krait Mk II"),
    "lakonminer": ("Type-11 Prospector", "Type-11"),
    "mamba": ("Mamba", "Mamba"),
    "mandalay": ("Mandalay", "Mandalay"),
    "mediumtransport01": ("Lynx Highliner", "Lynx Highliner"),
    "orca": ("Orca", "Orca"),
    "mediumsmuggler01": ("Copperhead", "Copperhead"),
    "panthermkii": ("Panther Clipper Mk II", "Panther Clipper Mk II"),
    "python": ("Python", "Python"),
    "python_nx": ("Python Mk II", "Python Mk II"),
    "pythonnx": ("Python Mk II", "Python Mk II"),
    "sidewinder": ("Sidewinder", "Sidewinder"),
    "smallcombat01_nx": ("Kestrel Mk II", "Kestrel Mk II"),
    "type6": ("Type-6 Transporter", "Type-6"),
    "type7": ("Type-7 Transporter", "Type-7"),
    "type8": ("Type-8 Transporter", "Type-8"),
    "type9": ("Type-9 Heavy", "Type-9"),
    "type9_military": ("Type-10 Defender", "Type-10"),
    "type10": ("Type-10 Defender", "Type-10"),
    "typex": ("Alliance Chieftain", "Alliance Chieftain"),
    "typex_2": ("Alliance Crusader", "Alliance Crusader"),
    "typex_3": ("Alliance Challenger", "Alliance Challenger"),
    "viper": ("Viper Mk III", "Viper Mk III"),
    "viper_mkiv": ("Viper Mk IV", "Viper Mk IV"),
    "vulture": ("Vulture", "Vulture"),
}


def ship_name(key: str | None, *, short: bool = False) -> str | None:
    """Le nom d'un vaisseau d'après sa clé de journal (« type8 » : « Type-8 Transporter », court « Type-8 ») ; une clé
    que la table ne connaît pas prend une forme lisible (« Mandalay », « Some Ship »), jamais la clé brute ; None sans
    clé."""
    if not key or not str(key).strip():
        return None
    found = SHIP_NAMES.get(str(key).strip().lower())
    if found is not None:
        return found[1] if short else found[0]
    return " ".join(part[:1].upper() + part[1:] for part in str(key).strip().replace("_", " ").split())


RES_SIGNAL_CLASSES: dict[str, str] = {
    "$MULTIPLAYER_SCENARIO14_TITLE;": "res",
    "$MULTIPLAYER_SCENARIO77_TITLE;": "res_low",
    "$MULTIPLAYER_SCENARIO78_TITLE;": "res_high",
    "$MULTIPLAYER_SCENARIO79_TITLE;": "res_hazardous",
}

# Lieux où l'on chasse, tels que le jeu les nomme au drop (`SupercruiseDestinationDrop`) : les RES, plus
# la balise de navigation, qui attire aussi les pirates.
DROP_SITE_CLASSES: dict[str, str] = {
    **RES_SIGNAL_CLASSES,
    "$MULTIPLAYER_SCENARIO42_TITLE;": "nav_beacon",
    "$MULTIPLAYER_SCENARIO80_TITLE;": "compromised_nav_beacon",
}

# Journal identifiers, not translations. The index distinguishes different sites
# of equal intensity. A PointRace zone never establishes Powerplay participation.
BGS_ZONE_CLASSES = {
    "$Warzone_PointRace_High": "bgs_cz_high",
    "$Warzone_PointRace_Med": "bgs_cz_med",
    "$Warzone_PointRace_Low": "bgs_cz_low",
}
LOCAL_COMBAT_SITES = frozenset(BGS_ZONE_CLASSES.values()) | {"compromised_nav_beacon"}


def local_combat_site(name: object) -> str | None:
    """Recognise only named local combat destinations, independently of client language."""
    if not isinstance(name, str):
        return None
    site = DROP_SITE_CLASSES.get(name)
    if site in LOCAL_COMBAT_SITES:
        return site
    base, _, index = name.partition(":#index=")
    if base in BGS_ZONE_CLASSES and re.fullmatch(r"[0-9]+;", index):
        return BGS_ZONE_CLASSES[base]
    return None


# Le jeu écrit le nom d'un carrier forteresse déjà localisé dans la langue du client, toujours le même, sans
# indicatif. Formes vérifiées : anglais et français dans les journaux ; allemand, russe et espagnol relevés par EDDN,
# stations tenues par une puissance (septembre 2026). Les autres langues sont à ajouter par configuration. Le nom
# doit être exact : « Forteresse » est aussi le nom de vraies stations (un Orbis et un Dodec de Col 285 Sector).
STRONGHOLD_CARRIER_NAMES: tuple[str, ...] = (
    "Stronghold Carrier",
    "Porte-vaisseaux de forteresse",
    "Hochburg-Carrier",
    "Носитель-база",
    "Portanaves bastión",
)

FLEET_CARRIER_CALLSIGN = re.compile(r"^[A-Z0-9]{3}-[A-Z0-9]{3}$")

# Les porte-vaisseaux des joueurs (classe Drake) et ceux d'escadron ne sont jamais des carriers forteresse, même
# quand leur nom le dit : le scan FSS les annonce `FleetCarrier` (« NOM XXX-XXX ») ou `SquadronCarrier` (« NOM |
# TAG ») ; relevés : « Stronghold Carrier VFW-N9Y », « STRONGHOLD CARRIER VBN-2QH », « COCHISE STRONGHOLD | AVG1 »
# (septembre 2026). Un carrier forteresse est un `StationMegaShip`.
PLAYER_CARRIER_SIGNAL_TYPES: frozenset[str] = frozenset({"FleetCarrier", "SquadronCarrier"})
PLAYER_CARRIER_STATION_TYPES: frozenset[str] = frozenset({"FleetCarrier", "SquadronCarrier"})
_CALLSIGN_SUFFIX = re.compile(r"(?:^|\s)[A-Z0-9]{3}-[A-Z0-9]{3}$")
_SQUADRON_TAG_SUFFIX = re.compile(r"\s\|\s*[A-Za-z0-9]{4}$")

# Squadron carriers can appear on EDDN with just a four-character tag and no docking-access or callsign field.
# Combine the tag with the carrier market-ID range. Permanent stations can also have four-character names.
CARRIER_MARKET_IDS: tuple[int, int] = (3_700_000_000, 3_789_600_000)
SQUADRON_TAG = re.compile(r"^[A-Z0-9]{4}$")


def commodity_symbol(name: str) -> str:
    """Normalise un nom de marchandise vers le symbole EDDN (`$platinum_name;` -> `platinum`)."""
    symbol = name.strip().lower()
    if symbol.startswith("$"):
        symbol = symbol[1:]
    if symbol.endswith("_name;"):
        symbol = symbol[:-6]
    return symbol.replace(" ", "").replace("-", "")


def is_fleet_carrier_name(name: str | None) -> bool:
    """Un porte-vaisseaux de flotte est identifié par son indicatif `XXX-XXX`."""
    return bool(name) and FLEET_CARRIER_CALLSIGN.match(name.strip()) is not None


def is_player_carrier_name(name: str | None) -> bool:
    """Nom d'un porte-vaisseaux de joueur ou d'escadron : indicatif `XXX-XXX` seul ou en fin de nom (signal FSS),
    ou étiquette d'escadron « NOM | TAG »."""
    if not name:
        return False
    text = name.strip()
    return _CALLSIGN_SUFFIX.search(text) is not None or _SQUADRON_TAG_SUFFIX.search(text) is not None


def is_squadron_carrier_market(market_id: int | None, name: str | None) -> bool:
    """Le marché d'un porte-vaisseaux d'escadron : un identifiant de la tranche des porte-vaisseaux
    (`CARRIER_MARKET_IDS`) et l'étiquette de quatre caractères pour tout nom. Les deux à la fois : une vraie station
    peut s'appeler « EY06 »."""
    if market_id is None or not name:
        return False
    low, high = CARRIER_MARKET_IDS
    return low <= int(market_id) < high and SQUADRON_TAG.match(name.strip()) is not None


def is_stronghold_carrier_name(name: str | None, carrier_names: Iterable[str] = STRONGHOLD_CARRIER_NAMES) -> bool:
    """Le nom exact que le jeu donne à un carrier forteresse, dans une des langues connues ; jamais celui d'un
    porte-vaisseaux de joueur ou d'escadron qui s'appellerait ainsi."""
    if not name or is_player_carrier_name(name):
        return False
    lowered = name.strip().lower()
    return any(lowered == candidate.strip().lower() for candidate in carrier_names)


def classify_signal(
    signal_name: str | None,
    signal_type: str | None,
    is_station: bool | None,
    carrier_names: Iterable[str] = STRONGHOLD_CARRIER_NAMES,
) -> str | None:
    """Classe un signal FSS ; renvoie None pour les signaux que le collecteur ne conserve pas."""
    if signal_name in RES_SIGNAL_CLASSES:
        return RES_SIGNAL_CLASSES[signal_name]
    if signal_type in ("Combat", "NavBeacon"):
        site = local_combat_site(signal_name)
        if site and (signal_type == "NavBeacon") == (site == "compromised_nav_beacon"):
            return site
        return None
    if signal_type == "ResourceExtraction":
        return "res"
    if signal_type in PLAYER_CARRIER_SIGNAL_TYPES:
        return None
    if signal_type in ("StationMegaShip", "Megaship") or is_station:
        if is_stronghold_carrier_name(signal_name, carrier_names):
            return "stronghold_carrier"
    return None


def classify_station(
    station_type: str | None,
    station_name: str | None,
    carrier_names: Iterable[str] = STRONGHOLD_CARRIER_NAMES,
    market_id: int | None = None,
) -> tuple[bool, bool]:
    """Renvoie (porte-vaisseaux de flotte, carrier forteresse). `market_id`, quand on le connaît, reconnaît aussi un
    porte-vaisseaux d'escadron nommé de sa seule étiquette (`is_squadron_carrier_market`)."""
    is_carrier = (
        station_type in PLAYER_CARRIER_STATION_TYPES
        or is_fleet_carrier_name(station_name)
        or is_squadron_carrier_market(market_id, station_name)
    )
    is_stronghold = (not is_carrier) and is_stronghold_carrier_name(station_name, carrier_names)
    return is_carrier, is_stronghold


# Ports orbitaux (holo-écrans) et mégavaisseaux (liaisons de données) : le jeu et Spansh ne les
# nomment pas pareil, d'où les deux écritures.
ORBITAL_PORT_TYPES: frozenset[str] = frozenset(
    {"coriolis", "orbis", "ocellus", "dodec", "coriolisstarport", "orbisstarport", "ocellusstarport", "dodecstarport"}
)
MEGASHIP_TYPES: frozenset[str] = frozenset({"megaship", "stationmegaship", "megashipstation"})


def _station_key(station_type: str | None) -> str:
    return "".join(str(station_type or "").lower().split())


def is_orbital_port(station_type: str | None) -> bool:
    """Un port orbital : c'est là que se piratent les holo-écrans."""
    return _station_key(station_type) in ORBITAL_PORT_TYPES


def is_megaship(station_type: str | None) -> bool:
    """Un mégavaisseau : c'est là que se scannent les liaisons de données."""
    return _station_key(station_type) in MEGASHIP_TYPES


# Les rangs de combat (`PilotRank` du journal) sont des termes du jeu : `emerit.terms`, famille `combat_rank`.


PAD_RANK: dict[str, int] = {"S": 1, "M": 2, "L": 3}


def commodity_symbol_from_display(name: str) -> str:
    """Symbole EDDN à partir d'un nom affiché (`Low Temperature Diamonds` -> `lowtemperaturediamond`) : les noms des
    deux clients, les formes courtes et les anciennes écritures (« Low Temp Diamonds », « Void Opals », « LTD ») sont
    les alias des termes du jeu (`terms.canonical`, data/game_terms.toml) ; un nom qu'ils ne connaissent pas se
    normalise."""
    return terms.canonical("commodity", name) or commodity_symbol(name)


def max_pad_from_counts(pads: dict[str, int] | None) -> str | None:
    """Plus grand pad d'après des comptes (`Large`/`Medium`/`Small`, ou `large_pads`/...)."""
    if not pads:
        return None

    def count(*keys: str) -> int:
        total = 0
        for key in keys:
            value = pads.get(key)
            if isinstance(value, int | float) and not isinstance(value, bool):
                total += int(value)
        return total

    if count("Large", "large", "large_pads") > 0:
        return "L"
    if count("Medium", "medium", "medium_pads") > 0:
        return "M"
    if count("Small", "small", "small_pads") > 0:
        return "S"
    return None


def pad_from_size(size: object) -> str | None:
    """Pad maximal d'après le code numérique d'Ardent (1 = petit, 2 = moyen, 3 = grand)."""
    return {1: "S", 2: "M", 3: "L"}.get(size) if isinstance(size, int) and not isinstance(size, bool) else None


# Les noms des marchandises (le court des colonnes étroites, celui du client dans les fiches, l'autre client en
# infobulle) sont des termes du jeu : `terms.term("commodity", symbole, short=…)`, data/game_terms.toml.
