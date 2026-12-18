# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Sélection, expurgation et indexation des événements de journal conservés."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from emerit import justice
from emerit.catalog import STRONGHOLD_CARRIER_NAMES, is_stronghold_carrier_name
from emerit.journal import power_goods
from emerit.records import EventRow

RETAINED_EVENTS: frozenset[str] = frozenset(
    {
        # session et version du jeu
        "Fileheader",
        "LoadGame",
        "ClearSavedGame",
        "NewCommander",
        "Shutdown",
        "Died",
        # bascule vers le mode Opération : ses mérites ne viennent d'aucun système de la carte
        "GameModeChange",
        # Combat context: social membership is separate from mode and reward sharing.
        "WingJoin",
        "WingAdd",
        "WingLeave",
        "JoinACrew",
        "QuitACrew",
        "ChangeCrewRole",
        "CrewMemberJoins",
        "CrewMemberQuits",
        "CrewMemberRoleChange",
        "CrewLaunchFighter",
        "EndCrewSession",
        "KickCrewMember",
        "LaunchFighter",
        "DockFighter",
        "FighterDestroyed",
        "VehicleSwitch",
        # les crimes : un meurtre au signal d'émissions de puissance paie des mérites (mesuré, 22 meurtres)
        "CommitCrime",
        "CrimeConfirm",
        "CrimeBountyPayoff",
        "Surrender",
        "Statistics",
        "Resurrect",
        # Powerplay
        "Powerplay",
        "PowerplayMerits",
        "PowerplayRank",
        "PowerplayJoin",
        "PowerplayLeave",
        "PowerplayDefect",
        "PowerplaySalary",
        "PowerplayVoucher",
        "PowerplayDeliver",
        "PowerplayCollect",
        "PowerplayFastTrack",
        # escadron : le jeu n'écrit que l'identité (aucun avantage, aucune faction mineure), mais la date
        # d'entrée borne les avantages — aucun ne valait avant elle (21/09/2026)
        "JoinedSquadron",
        "SquadronStartup",
        "LeftSquadron",
        "KickedFromSquadron",
        "DisbandedSquadron",
        # position et déplacements
        "Location",
        "FSDJump",
        "CarrierJump",
        "StartJump",
        "SupercruiseEntry",
        "SupercruiseExit",
        "SupercruiseDestinationDrop",
        "ApproachBody",
        "LeaveBody",
        "ApproachSettlement",
        # stations et marchés
        "Docked",
        "Undocked",
        "DockingRequested",
        "DockingGranted",
        "DockingDenied",
        "Market",
        "MarketSell",
        "MarketBuy",
        # minage et soute
        "MiningRefined",
        "ProspectedAsteroid",
        "AsteroidCracked",
        "LaunchDrone",
        # drones de la boucle de minage (2 octobre 2026) : achetés, revendus, synthétisés ; ils prennent une tonne de
        # soute chacun et bornent ce qu'une soute peut raffiner (`emerit.mining_loops`)
        "BuyDrones",
        "SellDrones",
        "Synthesis",
        "CollectCargo",
        "EjectCargo",
        "Cargo",
        "CargoTransfer",
        "ColonisationContribution",
        # le véhicule planétaire (4 octobre 2026) : le Rhino mine au sol dans sa propre soute ; sa sortie et son retour
        # bornent une session planétaire, et un transfert de cale pendant la sortie n'est pas un porte-vaisseaux
        "LaunchSRV",
        "DockSRV",
        "SRVDestroyed",
        # une capture d'écran (F10) porte ta position exacte sur un corps (corps, latitude, longitude, cap, altitude) :
        # prise pendant une sortie du Rhino, c'est le point GPS d'un gisement à extraire (D229, 6 octobre 2026)
        "Screenshot",
        # à pied (5 octobre 2026) : le temps passé à pied à quai (combinaisons, consommables, Apex) n'est pas celui
        # d'une escale de boucle de minage (`mining_loops._stops`)
        "Disembark",
        "Embark",
        *power_goods.EVENTS,
        # vaisseau
        "Loadout",
        "ShipyardSwap",
        "ShipyardNew",
        "StoredShips",
        "ShipyardBuy",
        "ShipyardSell",
        "ShipyardTransfer",
        "SetUserShipName",
        "SellShipOnRebuy",
        # scans qui paient des mérites : un vaisseau scanné jusqu'au bout (les étapes intermédiaires
        # sont écartées, elles seraient dix fois plus nombreuses) et une liaison de données relevée
        "ShipTargeted",
        "DataScanned",
        # un holo-écran repiraté : le jeu nomme la puissance affichée avant et après (mesuré, 11 piratages)
        "HoloscreenHacked",
        # signaux et corps
        "FSSSignalDiscovered",
        "SAASignalsFound",
        "SAAScanComplete",
        "Scan",
        "FSSDiscoveryScan",
        "FSSAllBodiesFound",
        "FSSBodySignals",
        # autres générateurs de mérites ou de contexte
        "Bounty",
        "FactionKillBond",
        "CapShipBond",
        "MissionAccepted",
        "MissionRedirected",
        "MissionCompleted",
        "MissionFailed",
        "MissionAbandoned",
        "RedeemVoucher",
        "SellExplorationData",
        "MultiSellExplorationData",
        "SellOrganicData",
        "SearchAndRescue",
        "CommunityGoalReward",
        "CommunityGoal",
        "Interdicted",
        "EscapeInterdiction",
    }
)

# Les signaux FSS sont très nombreux (porte-vaisseaux surtout) : seuls les RES et les mégavaisseaux sont gardés.
FSS_SIGNAL_TYPES_KEPT: frozenset[str] = frozenset({"ResourceExtraction", "StationMegaShip", "Megaship"})

# Champs personnels retirés avant stockage : le nom de commandant et les finances ne servent à rien ici.
REDACTED_FIELDS: dict[str, tuple[str, ...]] = {
    "LoadGame": ("Commander", "FID", "Credits", "Loan"),
    "ClearSavedGame": ("Name", "Commander", "FID"),
    "NewCommander": ("Name", "Commander", "FID"),
    "WingJoin": ("Others",),
    "WingAdd": ("Name",),
    "JoinACrew": ("Captain",),
    "CrewMemberJoins": ("Crew",),
    "CrewMemberQuits": ("Crew",),
    "CrewMemberRoleChange": ("Crew",),
    "CrewLaunchFighter": ("Crew",),
    "KickCrewMember": ("Crew",),
}
# Dans CommunityGoal, chaque objectif porte la contribution et le rang du joueur : retirés, le reste est public.
GOAL_PLAYER_FIELDS: frozenset[str] = frozenset({"PlayerContribution", "PlayerPercentileBand", "PlayerInTopRank"})

CONTEXT_EVENTS: frozenset[str] = frozenset({"Location", "FSDJump", "CarrierJump"})

# Ce que la relecture rejoue en plus des événements retenus (`journal/tailer.REPLAY_ON_RESCAN`) : changer cette
# valeur déclenche une relecture, quand une observation déjà stockée devient rejouable.
# 2 (19/09/2026) : états des factions d'un système et faction qui tient chaque station, lus des sauts et amarrages.
REPLAY_VERSION: str = "2"

# Empreinte de ce que le collecteur retient : quand elle change, une relecture des journaux complète le passé.
RETENTION_SIGNATURE: str = hashlib.sha1(
    "|".join(
        sorted(RETAINED_EVENTS) + sorted(FSS_SIGNAL_TYPES_KEPT) + sorted(GOAL_PLAYER_FIELDS) + [REPLAY_VERSION]
    ).encode()
).hexdigest()[:12]


def should_retain(ev: dict[str, Any], carrier_names: Iterable[str] = STRONGHOLD_CARRIER_NAMES) -> bool:
    event = ev.get("event")
    if event not in RETAINED_EVENTS:
        return False
    if event in power_goods.EVENTS:
        return power_goods.project(ev) is not None
    if event == "Statistics":
        return bool(justice.statistics(ev))
    if event == "Scan":
        return bool(ev.get("Rings")) or ev.get("Landable") is True
    if event == "ShipTargeted":
        return ev.get("ScanStage") == 3  # seul le scan complet paie ; le reste est du bruit de ciblage
    if event == "FSSSignalDiscovered":
        return ev.get("SignalType") in FSS_SIGNAL_TYPES_KEPT or is_stronghold_carrier_name(
            ev.get("SignalName"), carrier_names
        )
    return True


def redact(ev: dict[str, Any]) -> dict[str, Any]:
    event = str(ev.get("event"))
    if event in power_goods.EVENTS:
        return power_goods.project(ev) or {"event": event, "timestamp": ev.get("timestamp")}
    if event == "MissionRedirected":
        return {key: ev[key] for key in ("timestamp", "event", "MissionID", "NewDestinationSystem") if key in ev}
    if event == "Statistics":
        return {"timestamp": ev.get("timestamp"), "event": event, **justice.statistics(ev)}
    if event in ("CrimeConfirm", "CrimeBountyPayoff", "Surrender"):
        receipt = {"timestamp": ev.get("timestamp"), "event": event, "Jurisdictions": justice.authorities(ev)}
        if event == "CrimeBountyPayoff":
            for key, limit in (("WasGlobalPayoff", 1), ("MaxTierPaidOff", 5)):
                if type(ev.get(key)) is int and 0 <= ev[key] <= limit:
                    receipt[key] = ev[key]
        return receipt
    if event == "CommunityGoal" and isinstance(ev.get("CurrentGoals"), list):
        goals = [
            {key: value for key, value in goal.items() if key not in GOAL_PLAYER_FIELDS}
            if isinstance(goal, dict)
            else goal
            for goal in ev["CurrentGoals"]
        ]
        return {**ev, "CurrentGoals": goals}
    fields = REDACTED_FIELDS.get(event)
    if not fields:
        return ev
    return {key: value for key, value in ev.items() if key not in fields}


class JournalContext:
    """Dernier système connu, pour indexer les événements qui ne portent pas leur position."""

    __slots__ = ("system_address", "star_system")

    def __init__(self, system_address: int | None = None, star_system: str | None = None) -> None:
        self.system_address = system_address
        self.star_system = star_system

    def update(self, ev: dict[str, Any]) -> None:
        if ev.get("event") in CONTEXT_EVENTS:
            address = ev.get("SystemAddress")
            if isinstance(address, int) and not isinstance(address, bool):
                self.system_address = address
                name = ev.get("StarSystem")
                self.star_system = name if isinstance(name, str) else None

    def to_meta(self) -> str:
        return json.dumps({"system_address": self.system_address, "star_system": self.star_system})

    @classmethod
    def from_meta(cls, text: str) -> JournalContext:
        try:
            data = json.loads(text)
        except ValueError:
            return cls()
        address = data.get("system_address")
        return cls(address if isinstance(address, int) else None, data.get("star_system"))


def _text_field(ev: dict[str, Any], key: str) -> str | None:
    value = ev.get(key)
    return value if isinstance(value, str) and value else None


def _int_field(ev: dict[str, Any], key: str) -> int | None:
    value = ev.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def build_row(ev: dict[str, Any], line_no: int, byte_offset: int, context: JournalContext) -> EventRow:
    payload = json.dumps(redact(ev), ensure_ascii=False, separators=(",", ":"))
    system_address = _int_field(ev, "SystemAddress")
    star_system = _text_field(ev, "StarSystem") or _text_field(ev, "SystemName")
    if system_address is None:
        system_address = context.system_address
        star_system = star_system or context.star_system
    elif star_system is None and system_address == context.system_address:
        star_system = context.star_system
    return EventRow(
        line_no=line_no,
        byte_offset=byte_offset,
        timestamp=str(ev.get("timestamp", "")),
        event=str(ev.get("event", "")),
        system_address=system_address,
        star_system=star_system,
        market_id=_int_field(ev, "MarketID"),
        body_id=_int_field(ev, "BodyID"),
        payload=payload,
    )
