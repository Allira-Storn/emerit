# SPDX-License-Identifier: GPL-3.0-or-later
"""Read dated public system, faction and fixed-port evidence from daily EDDN files."""

from __future__ import annotations

import bz2
import json
import math
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from emerit import history, seed_observations
from emerit.bgs import roster_names
from emerit.catalog import classify_station, is_megaship
from emerit.eddn.normalize import SCHEMA_JOURNAL
from emerit.observations import economy_name, factions_list, pp_observation_from_event, station_from_event
from emerit.records import StationSighting
from emerit.seed_markets import fixed_station
from emerit.storage import repo
from emerit.storage.faction_states import StateReading


def _files(root: Path, cutoff: datetime):
    for directory in sorted(root.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]")):
        if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
            continue
        try:
            day = date.fromisoformat(directory.name)
        except ValueError:
            continue
        if day >= cutoff.date():
            continue
        for event in history.ARCHIVE_EVENTS:
            path = directory / history.archive_url(day, event).rsplit("/", 1)[1]
            if not path.is_symlink() and not path.is_junction() and path.is_file():
                yield path, event


def _roster(message, game_version=None):
    members = message.get("Factions")
    if roster_names(message) is None:
        return None
    if any(
        not isinstance(member, dict)
        or any(
            member.get(key) is not None and not isinstance(member[key], list)
            for key in ("ActiveStates", "PendingStates", "RecoveringStates")
        )
        for member in members
    ):
        return None
    rows = factions_list(message, game_version)
    for row, member in zip(rows, members, strict=True):
        if not isinstance(member.get("FactionState"), str):
            row["state"] = None
        if row["influence"] is not None and not 0 <= row["influence"] <= 1:
            return None
        for key in ("active", "pending", "recovering"):
            row[key] = sorted(set(row[key]))
    return sorted(rows, key=lambda row: row["name"])


def _port(message, at, carriers):
    kind = message.get("StationType")
    market = message.get("MarketID")
    if (
        message["event"] != "Location"
        or message.get("Docked") is not True
        or type(market) is not int
        or not 0 < market < (1 << 63)
        or not isinstance(kind, str)
        or not fixed_station(kind)
    ):
        return None
    station = station_from_event(message, source="archive", seen_at=at, carrier_names=carriers)
    if station is None or station.is_carrier or station.is_stronghold_carrier:
        return None
    if station.station_economy is not None and not isinstance(station.station_economy, str):
        return None
    if station.dist_from_star_ls is not None and not math.isfinite(station.dist_from_star_ls):
        return None
    services = message.get("StationServices")
    station.services = (
        sorted(set(services)) if isinstance(services, list) and all(isinstance(s, str) for s in services) else None
    )
    return station


def _same_location(left, right):
    return left[0].casefold() == right[0].casefold() and math.dist(left[1], right[1]) < 0.001


def _live_game(version):
    if not isinstance(version, str):
        return False
    major = version.partition(".")[0]
    return major.isascii() and major.isdigit() and int(major) >= 4


def _packet(line, event, end, tolerance):
    packet = json.loads(line)
    if not isinstance(packet, dict) or packet.get("$schemaRef") != SCHEMA_JOURNAL:
        return None
    msg = packet.get("message")
    header = packet.get("header")
    if (
        not isinstance(msg, dict)
        or msg.get("event") != event
        or not isinstance(header, dict)
        or not _live_game(header.get("gameversion"))
    ):
        return None
    at = history.archive_stamp(msg, header, end, tolerance)
    if at is None:
        return None
    return msg, at, header.get("gameversion")


def _in_area(msg, center, radius):
    address, name, pos = msg.get("SystemAddress"), msg.get("StarSystem"), msg.get("StarPos")
    return not (
        type(address) is not int
        or not 0 < address < (1 << 63)
        or not isinstance(name, str)
        or not name.strip()
        or not isinstance(pos, list)
        or len(pos) != 3
        or not all(type(n) in (int, float) and math.isfinite(n) for n in pos)
        or math.dist(center, pos) > radius
    )


@dataclass
class _Place:
    identity: tuple[str, tuple[float, ...]]
    seen_at: str
    population: int | None = None
    population_at: str = ""


class _Map:
    def __init__(self, conn):
        self.known = {
            address: (name, (x, y, z))
            for address, name, x, y, z in conn.execute(
                "SELECT system_address,name,x,y,z FROM systems WHERE name IS NOT NULL"
                " AND x IS NOT NULL AND y IS NOT NULL AND z IS NOT NULL"
            )
        }
        self.new = {}
        self.bad_systems = set()
        self.ports = {}
        self.fixed = set()
        self.bad_ports = set()

    def observe_system(self, msg, at):
        address = msg["SystemAddress"]
        identity = msg["StarSystem"], tuple(msg["StarPos"])
        if address in self.known:
            return _same_location(self.known[address], identity)
        if address in self.bad_systems:
            return False
        place = self.new.get(address)
        if place is None:
            place = self.new[address] = _Place(identity, at)
        elif not _same_location(place.identity, identity):
            self.bad_systems.add(address)
            return False
        place.seen_at = max(at, place.seen_at)
        number = msg.get("Population")
        if type(number) is int and 0 <= number < (1 << 63):
            if at > place.population_at:
                place.population, place.population_at = number, at
            elif at == place.population_at and number != place.population:
                place.population = None
        return True

    def observe_port(self, msg, at, carriers):
        event = msg["event"]
        if event != "CarrierJump" and not (event == "Location" and msg.get("Docked") is True):
            return None
        market, name, kind = msg.get("MarketID"), msg.get("StationName"), msg.get("StationType")
        if type(market) is not int or not 0 < market < (1 << 63) or not isinstance(name, str) or not name:
            return None
        identity = (msg["SystemAddress"], name.casefold())
        if self.ports.setdefault(market, identity) != identity:
            self.bad_ports.add(market)
        if not isinstance(kind, str):
            return None
        if event == "CarrierJump" or any(classify_station(kind, name, carriers, market)) or is_megaship(kind):
            self.bad_ports.add(market)
            return None
        port = _port(msg, at, carriers)
        if port:
            self.fixed.add(market)
        return port

    def finish(self, conn):
        for market, identity in self.ports.items():
            old = conn.execute(
                "SELECT system_address,station_name,is_carrier,is_stronghold_carrier FROM stations WHERE market_id=?",
                (market,),
            ).fetchone()
            if old and (identity != (old[0], (old[1] or "").casefold()) or old[2] or old[3]):
                self.bad_ports.add(market)
        inhabited = {self.ports[m][0] for m in self.fixed - self.bad_ports}
        for address, place in self.new.items():
            if address not in inhabited and not place.population:
                self.bad_systems.add(address)
            if address not in self.bad_systems:
                name, pos = place.identity
                repo.upsert_system(conn, address, name, *pos, place.seen_at, place.population)


def read(conn, root, settings, cutoff, center, radius, powers):
    catalog = _Map(conn)
    files = list(_files(root, cutoff))
    if not files:
        raise ValueError("No daily public archive files")
    for path, event in files:
        end = history.archive_day_end(path)
        with bz2.open(path, "rb") as stream:
            for line in stream:
                try:
                    admitted = _packet(line, event, end, settings.eddn_future_tolerance_seconds)
                    if admitted is None:
                        continue
                    msg, at, game_version = admitted
                    market = msg.get("MarketID")
                    if type(market) is int and 0 < market < (1 << 63):
                        if event == "CarrierJump":
                            catalog.bad_ports.add(market)
                        elif event == "Location" and msg.get("Docked") is True:
                            kind, name = msg.get("StationType"), msg.get("StationName")
                            if isinstance(kind, str) and (
                                any(
                                    classify_station(
                                        kind,
                                        name if isinstance(name, str) else None,
                                        settings.stronghold_carrier_names,
                                        market,
                                    )
                                )
                                or is_megaship(kind)
                            ):
                                catalog.bad_ports.add(market)
                    if not _in_area(msg, center, radius) or not catalog.observe_system(msg, at):
                        continue
                    port = catalog.observe_port(msg, at, settings.stronghold_carrier_names)
                    if port:
                        _port_receipts(conn, port, msg, at)
                    system_owner = msg.get("SystemFaction")
                    if (
                        isinstance(system_owner, dict)
                        and isinstance(system_owner.get("Name"), str)
                        and system_owner["Name"].strip()
                    ):
                        seed_observations.receipt(
                            conn, "owner", msg["SystemAddress"], at, system_owner["Name"], "archive"
                        )
                    roster = _roster(msg, game_version)
                    if roster:
                        seed_observations.receipt(conn, "roster", msg["SystemAddress"], at, roster, "archive")
                        economy = economy_name(msg.get("SystemEconomy"))
                        if economy:
                            seed_observations.receipt(
                                conn, "roster_economy", msg["SystemAddress"], at, economy, "archive"
                            )
                    obs = pp_observation_from_event(msg, source="archive", gateway_at=None)
                    if obs:
                        seed_observations.power_receipt(conn, obs, powers, cutoff)
                except (ValueError, TypeError, OverflowError, RecursionError):
                    continue
    catalog.finish(conn)
    _install_ports(conn, catalog.bad_ports, catalog.bad_systems)
    rosters = _install_rosters(conn, catalog.bad_systems)
    _install_owners(conn, catalog.bad_systems)
    return rosters, catalog.bad_ports


def _port_receipts(conn, port, msg, at):
    data = asdict(port)
    owner = data.pop("controlling_faction")
    seed_observations.receipt(conn, "port", port.market_id, at, data, "archive")
    if not owner:
        return
    seed_observations.receipt(conn, "port_owner", port.market_id, at, owner, "archive")
    original = msg["StationFaction"]
    reading = StateReading.from_owner(original)
    if (reading and reading.contested) or (reading is None and original.get("ActiveStates") is not None):
        seed_observations.receipt(conn, "port_state", port.market_id, at, None, "archive")
        return
    display = original.get("FactionState")
    if not isinstance(display, str):
        display = None
    if display or reading and reading.complete:
        # Reconstruct only native state facts. Reputation or other properties of
        # a station owner never enter the temporary receipt or the public file.
        state = {"Name": owner}
        if display:
            state["FactionState"] = display
        if reading and reading.complete:
            state["ActiveStates"] = [{"State": key} for key in sorted(reading.states)]
        seed_observations.receipt(conn, "port_state", port.market_id, at, state, "archive")


def _port_latest(conn, kind, market):
    row = conn.execute(
        "SELECT at,payload FROM temp.seed_receipts WHERE kind=? AND identity=? AND payload IS NOT NULL"
        " ORDER BY at DESC LIMIT 1",
        (kind, market),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row else ("", None)


def _install_ports(conn, bad_ports, bad_systems):
    for market, at, data, _ in seed_observations.latest(conn, "port"):
        if market in bad_ports or data["system_address"] in bad_systems:
            continue
        old = conn.execute(
            "SELECT system_address,station_name,last_seen_at,is_carrier,is_stronghold_carrier,station_type,"
            "controlling_faction,faction_state_at FROM stations WHERE market_id=?",
            (market,),
        ).fetchone()
        if old and (
            old[0] != data["system_address"]
            or (old[1] or "").casefold() != data["station_name"].casefold()
            or old[3]
            or old[4]
            or is_megaship(old[5])
        ):
            continue
        if old and old[6]:
            seed_observations.receipt(conn, "port_owner", market, old[2], old[6], "spansh")
        owner_at, owner = _port_latest(conn, "port_owner", market)
        if old and old[6] and old[2] >= owner_at:
            owner_at, owner = old[2], old[6]
        if not old or old[2] < at:
            repo.upsert_station(conn, StationSighting(**data, controlling_faction=owner))
        if not owner:
            continue
        # A geometry-only visit can follow the latest owner receipt. An earlier
        # state applies only while its named faction has continuously owned this port.
        if old and (old[6] != owner or _interrupted(conn, "port_owner", market, old[7], owner_at, owner)):
            conn.execute(
                "UPDATE stations SET controlling_faction=?,faction_state=NULL,faction_state_at=NULL,"
                " faction_state_observed=0 WHERE market_id=?",
                (owner, market),
            )
        state = conn.execute(
            "SELECT s.at,s.payload FROM temp.seed_receipts s JOIN temp.seed_receipts o"
            " ON o.identity=s.identity AND o.at=s.at AND o.kind='port_owner'"
            " WHERE s.kind='port_state' AND s.identity=? AND s.at<=? AND json_extract(o.payload,'$')=?"
            " AND json_extract(s.payload,'$.Name')=? ORDER BY s.at DESC LIMIT 1",
            (market, owner_at, owner, owner),
        ).fetchone()
        if state and not _interrupted(conn, "port_owner", market, state[0], owner_at, owner):
            native = json.loads(state[1])
            repo.set_station_faction(conn, market, native.get("FactionState"), None, state[0], native)


def _install_rosters(conn, bad_systems):
    rosters = 0
    for address, at, rows, _ in seed_observations.latest(conn, "roster"):
        if address in bad_systems:
            continue
        newer = conn.execute(
            "SELECT 1 FROM system_factions WHERE system_address=? AND julianday(observed_at)>julianday(?) LIMIT 1",
            (address, at),
        ).fetchone()
        if newer:
            continue
        facts = dict(
            conn.execute(
                "SELECT kind,json_extract(payload,'$') FROM temp.seed_receipts"
                " WHERE identity=? AND at=? AND kind IN ('owner','roster_economy') AND payload IS NOT NULL",
                (address, at),
            )
        )
        name = (facts.get("owner") or "").casefold()
        member = next((row for row in rows if row["name"].casefold() == name), None)
        economy = facts.get("roster_economy")
        reading = (None, None, (), economy, ())
        if member:
            state = member["state"] if member["active_observed"] else None
            active = member["active"] if member["active_observed"] else ()
            reading = (member["name"], state, active, economy, member["pending"])
        repo.set_system_factions(conn, address, rows, at, "archive", True, reading)
        rosters += 1
    return rosters


def _install_owners(conn, bad_systems):
    for address, at, owner, _ in seed_observations.latest(conn, "owner"):
        if address in bad_systems:
            continue
        roster = conn.execute(
            "SELECT members FROM system_faction_rosters WHERE system_address=?"
            " AND julianday(observed_at)>=julianday(?)",
            (address, at),
        ).fetchone()
        if roster and owner.casefold() not in {name.casefold() for name in json.loads(roster[0])}:
            continue
        current = conn.execute(
            "SELECT controlling_faction,faction_state_at FROM systems WHERE system_address=?", (address,)
        ).fetchone()
        if current and (not current[1] or current[1] < at):
            if current[0] != owner or _interrupted(conn, "owner", address, current[1], at, owner):
                # The former controller's state does not carry across a handover,
                # including a departure and return by the same faction.
                repo.set_system_faction(conn, address, owner, None, (), None, at)


def _interrupted(conn, kind, identity, after, until, owner):
    return (
        conn.execute(
            "SELECT 1 FROM temp.seed_receipts WHERE kind=? AND identity=? AND at>? AND at<=?"
            " AND json_extract(payload,'$')<>? LIMIT 1",
            (kind, identity, after or "", until, owner),
        ).fetchone()
        is not None
    )
