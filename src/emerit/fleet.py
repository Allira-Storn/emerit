# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded private fleet observations and pure advice-ship resolution."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import sqlite3
import uuid
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any

from emerit import fleet_history
from emerit.catalog import mining_tool_counts
from emerit.powerplay import parse_timestamp
from emerit.ship_weapons import profile_from_loadout

DATASET_KEY = "fleet:dataset_id"
MAX_PAYLOAD_BYTES = 1024 * 1024
MAX_READ_BYTES = 32 * 1024 * 1024
MAX_CHANGES = 2000
# A full page of context rows can prefetch up to 4 MiB of small payloads.
INLINE_CONTEXT_BYTES = 2048
MAX_SHIPS = 1000
PAGE_SIZE = 100
MAX_MODULES = 256
REFERENCE_DAYS = 31
MAX_REFERENCE_LOADOUTS = 256
MAX_ROLE_SELECTIONS = 5
CONTEXT_EVENTS = (
    "LoadGame",
    "ClearSavedGame",
    "NewCommander",
    "StoredShips",
    "ShipyardBuy",
    "ShipyardSell",
    "ShipyardTransfer",
    "SetUserShipName",
    "SellShipOnRebuy",
    "ShipyardSwap",
    "ShipyardNew",
    "Died",
    "Resurrect",
    "GameModeChange",
)
FLEET_EVENTS = frozenset((*CONTEXT_EVENTS, "Loadout"))


def dataset_id(value: Any) -> str | None:
    """Validate a local collection identity without repairing its stored value."""
    if not isinstance(value, str):
        return None
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError):
        return None
    return value if str(parsed) == value else None


def initialize_dataset(conn: sqlite3.Connection) -> None:
    """Create only a missing dataset identity within the caller's write transaction."""
    conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES (?,?)", (DATASET_KEY, str(uuid.uuid4())))


def scope_for(collection: Any, fid: Any) -> str | None:
    """Observe a private owner before the raw identity is redacted."""
    identifier = dataset_id(collection)
    if identifier is None or not isinstance(fid, str) or not fid or len(fid) > 256:
        return None
    try:
        raw = fid.encode("utf-8")
    except UnicodeError:
        return None
    return hmac.new(uuid.UUID(identifier).bytes, raw, hashlib.sha256).hexdigest()


def identity_cursor(collection: Any, current: str | None, event: Mapping[str, Any]) -> str | None:
    """Keep identity local to one file; an unknown startup clears a previous owner."""
    if event.get("event") in ("Commander", "LoadGame", "NewCommander", "ClearSavedGame"):
        return scope_for(collection, event.get("FID"))
    return current


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _real(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value) if math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_member")
        result[key] = value
    return result


def _constant(_value: str) -> Any:
    raise ValueError("nonfinite_member")


def _payload(text: str, budget: list[int], history: fleet_history.FleetHistory | None = None) -> dict[str, Any]:
    raw = text.encode("utf-8")
    size = len(raw)
    if size > MAX_PAYLOAD_BYTES or budget[0] + size > MAX_READ_BYTES:
        raise ValueError("read_budget_exceeded")
    budget[0] += size
    return history.payload(raw, text, _decode_payload) if history is not None else _decode_payload(text)


def _decode_payload(text: str) -> dict[str, Any]:
    try:
        result = json.loads(text, object_pairs_hook=_members, parse_constant=_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid_payload") from exc
    if not isinstance(result, dict):
        raise ValueError("invalid_payload")
    stack = [(result, 0)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > 50000 or depth > 64:
            raise ValueError("read_budget_exceeded")
        if isinstance(value, dict):
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("invalid_payload")
    return result


def _reference(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: row[key] for key in ("event_id", "file_name", "line_no", "timestamp")} | {
        "sha256": hashlib.sha256(row["payload"].encode("utf-8")).hexdigest(),
    }


def _token(row: Mapping[str, Any]) -> str:
    return f"{row['file_name']}:{row['line_no']}:{row['event']}:{row['timestamp']}"


def _order(row: Mapping[str, Any]) -> tuple[datetime, str, int]:
    return parse_timestamp(row["timestamp"]), row["file_name"], row["line_no"]


def _empty(now: datetime, reason: str, collection: str | None = None) -> dict[str, Any]:
    return {
        "status": "unknown",
        "complete": False,
        "reasons": [reason],
        "dataset_id": collection,
        "commander_scope": None,
        "mode": None,
        "current_key": None,
        "inventory_at": None,
        "computed_at": now.isoformat(),
        "ships": [],
        "selected": None,
        "revision": None,
    }


def _new_ship(collection: str, scope: str, identity: int, continuity: str) -> dict[str, Any]:
    return {
        "key": (collection, scope, identity, continuity),
        "ship_id": identity,
        "model": None,
        "name": None,
        "ident": None,
        "ownership": "unconfirmed",
        "location": None,
        "location_at": None,
        "at": None,
        "loadout_ref": None,
        "status": "unknown",
    }


def _mining_equipment(payload: Mapping[str, Any], rules: Any) -> dict[str, Any]:
    """Compact facts from this continuity's admitted outfit, without raw modules."""
    modules = payload["Modules"]
    items = [m["Item"].lower() for m in modules if isinstance(m, dict) and isinstance(m.get("Item"), str)]
    complete = len(items) == len(modules)
    return {
        "capacity": _integer(payload.get("CargoCapacity")),
        "maximum_jump_range": _real(payload.get("MaxJumpRange")),
        "tool_counts": mining_tool_counts(items) if complete else None,
        "vehicle": next((key for key in rules.rhino.vehicles if key in items), None),
        "hangars": tuple(
            key
            for key, prefixes in rules.mining_vehicle_hangars.items()
            if any(item.startswith(prefixes) for item in items)
        ),
    }


def _launched_vehicles(
    conn: sqlite3.Connection, scope: str, now: datetime, rules: Any, remaining: int
) -> dict[int, tuple[str, str]]:
    """Attach each recent launch to its exact preceding outfit within one journal.

    A mode, ship, save or life boundary invalidates the association. Later
    destruction supersedes an earlier launch from that same loadout.
    """
    per_launch = min(MAX_PAYLOAD_BYTES, 65_536, remaining // PAGE_SIZE)
    if per_launch <= 0:
        return {}
    rows = conn.execute(
        "SELECT e.event,e.timestamp,CASE WHEN length(CAST(e.payload AS BLOB))<=?"
        " THEN e.payload END, (SELECT p.event_id FROM journal_events p"
        " WHERE p.file_id=e.file_id AND p.line_no<e.line_no AND p.commander_scope=e.commander_scope"
        " AND p.event IN ('Loadout','LoadGame','GameModeChange','ShipyardBuy','ShipyardSwap','ShipyardNew',"
        " 'NewCommander','ClearSavedGame','Died','Resurrect') ORDER BY p.line_no DESC LIMIT 1)"
        " FROM (SELECT event, timestamp, payload, file_id, line_no, commander_scope FROM journal_events"
        " WHERE commander_scope=? AND event IN ('LaunchSRV','SRVDestroyed')"
        " ORDER BY timestamp DESC,event_id DESC LIMIT ?) e ORDER BY e.timestamp DESC,e.file_id DESC,e.line_no DESC",
        (per_launch, scope, PAGE_SIZE),
    )
    seen, vehicles = set(), {}
    for kind, at, raw, previous in rows:
        if previous is None or previous in seen:
            continue
        seen.add(previous)
        if kind == "LaunchSRV" and isinstance(raw, str):
            try:
                payload = json.loads(raw, object_pairs_hook=_members, parse_constant=_constant)
                vehicle = payload.get("SRVType")
                if (
                    isinstance(vehicle, str)
                    and vehicle.lower() in rules.rhino.vehicles
                    and parse_timestamp(payload.get("timestamp")) == parse_timestamp(at)
                    and payload.get("event") == kind
                    and parse_timestamp(at) <= now
                ):
                    vehicles[previous] = vehicle.lower(), at
            except (ValueError, TypeError, AttributeError, RecursionError):
                continue
    return vehicles


def travel_signature(payload: Mapping[str, Any]) -> str | None:
    """Identify the received technical configuration used by travel estimates."""
    modules = payload.get("Modules")
    if not isinstance(modules, list):
        return None
    relevant = []
    for module in modules:
        item = module.get("Item") if isinstance(module, Mapping) else None
        if (
            isinstance(item, str)
            and not item.casefold().startswith("hpt_")
            and any(
                part in item.lower() for part in ("hyperdrive", "fsd", "fueltank", "fuelscoop", "engine", "cargorack")
            )
        ):
            relevant.append(
                {
                    "slot": module.get("Slot"),
                    "item": item,
                    "engineering": module.get("Engineering") if isinstance(module.get("Engineering"), dict) else None,
                }
            )
    if not relevant:
        return None
    technical = {
        "ship": payload.get("Ship"),
        "capacity": _integer(payload.get("CargoCapacity")),
        "maximum_jump_range": _real(payload.get("MaxJumpRange")),
        "unladen_mass": _real(payload.get("UnladenMass")),
        "modules": relevant,
    }
    return hashlib.sha256(json.dumps(technical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def configuration_signature(payload: Mapping[str, Any]) -> str | None:
    """Identify a complete native loadout independently of its receipt time."""
    values = {key: value for key, value in payload.items() if key not in {"event", "timestamp"}}
    try:
        raw = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except ValueError:
        return None
    return hashlib.sha256(raw).hexdigest()


def _read(
    conn: sqlite3.Connection,
    rules: Any,
    now: datetime,
    selection: Any,
    page: int,
    requests: tuple[tuple[Any, Mapping[str, Any] | None], ...] = (),
    *,
    reference_history: bool = True,
) -> dict[str, Any]:
    stored = conn.execute("SELECT value FROM meta WHERE key=?", (DATASET_KEY,)).fetchone()
    collection = dataset_id(stored[0]) if stored else None
    if collection is None:
        return _empty(now, "dataset_identity_unknown")
    columns = (
        "SELECT e.event_id,e.file_id,f.file_name,e.line_no,e.timestamp,e.event,e.commander_scope,"
        "e.fleet_ship_id,length(CAST(e.payload AS BLOB)) AS payload_bytes"
    )
    sources = " FROM journal_events e JOIN journal_files f ON f.file_id=e.file_id"
    projection = columns + sources
    starts = list(
        conn.execute(
            projection + " WHERE e.event IN ('LoadGame','NewCommander','ClearSavedGame')"
            " ORDER BY e.timestamp DESC,e.file_id DESC,e.line_no DESC,e.event_id DESC LIMIT 2"
        )
    )
    if not starts or not starts[0]["commander_scope"]:
        return _empty(now, "identity_unknown", collection)
    if (
        len(starts) == 2
        and starts[0]["timestamp"] == starts[1]["timestamp"]
        and starts[0]["file_id"] != starts[1]["file_id"]
    ):
        return _empty(now, "native_order_ambiguous", collection)
    scope = starts[0]["commander_scope"]
    floor = (now - timedelta(days=REFERENCE_DAYS)).isoformat()
    metadata_by_id: dict[int, sqlite3.Row] = {}
    decoded: dict[int, dict[str, Any]] = {}
    budget = [0]
    history = fleet_history.for_reader(conn)
    historical_partial = False

    def collect(rows: Any) -> None:
        for row in rows:
            metadata_by_id[row["event_id"]] = row

    def receive(meta: Any) -> dict[str, Any]:
        identity = meta["event_id"]
        if identity not in decoded:
            if meta["payload_bytes"] > MAX_PAYLOAD_BYTES:
                raise ValueError("read_budget_exceeded")
            row = dict(meta)
            raw = row.pop("context_bytes", None)
            text = None
            if raw is not None:
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    pass  # Let the original SQLite text read report invalid storage when this row is needed.
            if text is None:
                text = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (identity,)).fetchone()[0]
            row["payload"] = text
            row["data"] = _payload(row["payload"], budget, history)
            _order(row)
            decoded[identity] = row
        return decoded[identity]

    requested_sources = set()
    exact_queries = set()
    for requested_key, reference in requests:
        if reference is None or requested_key[:2] != (collection, scope):
            continue
        source = tuple(reference[name] for name in ("file_name", "line_no", "timestamp", "sha256"))
        query_key = (requested_key[2], source)
        if query_key in exact_queries:
            continue
        exact_queries.add(query_key)
        exact = list(
            conn.execute(
                projection + " WHERE f.file_name=? AND e.line_no=? AND e.event='Loadout'"
                " AND e.commander_scope=? AND e.fleet_ship_id=? AND e.timestamp=? LIMIT 2",
                (reference["file_name"], reference["line_no"], scope, requested_key[2], reference["timestamp"]),
            )
        )
        if len(exact) == 1 and _reference(receive(exact[0]))["sha256"] == reference["sha256"]:
            requested_sources.add(source)
            collect(exact)

    active = receive(starts[0])
    kinds = ",".join("?" for _ in CONTEXT_EVENTS)
    # Fetch bytes so a discarded overflow row never forces text conversion. SQLite casts
    # text to BLOB in the database encoding; other encodings use its normal text reader.
    context_meta = list(
        conn.execute(
            columns + ",CASE WHEN CAST('A' AS BLOB)=x'41' AND typeof(e.payload)='text'"
            " AND length(CAST(e.payload AS BLOB))<=? THEN CAST(e.payload AS BLOB) END AS context_bytes"
            + sources
            + f" WHERE e.commander_scope=? AND e.event IN ({kinds})"
            " ORDER BY e.timestamp DESC,e.file_id DESC,e.line_no DESC,e.event_id DESC LIMIT ?",
            (INLINE_CONTEXT_BYTES, scope, *CONTEXT_EVENTS, MAX_CHANGES + 1),
        )
    )
    if len(context_meta) > MAX_CHANGES:
        if any(reference is not None for _, reference in requests):
            return _empty(now, "read_budget_exceeded", collection)
        historical_partial = True
        context_meta = context_meta[:MAX_CHANGES]
    collect(context_meta)
    collect(starts[:1])
    contexts = sorted((receive(meta) for meta in context_meta), key=_order)
    intervals = []
    opened: dict[int, dict[str, Any]] = {}
    startup: dict[int, dict[str, Any]] = {}
    first_mode: set[int] = set()
    for row in contexts:
        kind, file_id = row["event"], row["file_id"]
        if kind in ("NewCommander", "ClearSavedGame"):
            for interval in opened.values():
                interval["end"] = row
            opened.clear()
            startup.clear()
            first_mode.clear()
        elif kind == "LoadGame":
            if file_id in opened:
                opened.pop(file_id)["end"] = row
            startup[file_id] = row
            first_mode.add(file_id)
        elif kind == "GameModeChange":
            if file_id in opened:
                opened.pop(file_id)["end"] = row
            if row["data"].get("GameMode") == "MainGame":
                begin = startup[file_id] if file_id in first_mode and file_id in startup else row
                interval = {"begin": begin, "end": None}
                intervals.append(interval)
                opened[file_id] = interval
            first_mode.discard(file_id)
    intervals.sort(key=lambda item: _order(item["begin"]), reverse=True)
    ids = list(
        conn.execute(
            "SELECT DISTINCT fleet_ship_id FROM journal_events WHERE commander_scope=?"
            " AND event='Loadout' AND fleet_ship_id IS NOT NULL LIMIT ?",
            (scope, MAX_SHIPS + 1),
        )
    )
    if len(ids) > MAX_SHIPS:
        return _empty(now, "read_budget_exceeded", collection)

    def startup_ship_id(data: dict[str, Any]) -> int | None:
        # A ground vehicle can report the same number as a stored hull.
        return None if rules.rhino.mines(data.get("Ship")) else _integer(data.get("ShipID"))

    wanted_id = (
        selection[2] if isinstance(selection, tuple | list) and len(selection) == 4 else startup_ship_id(active["data"])
    )
    latest_ship = conn.execute(
        projection + " WHERE e.commander_scope=? AND e.event IN ('Loadout','ShipyardSwap','ShipyardNew')"
        " AND e.timestamp>=? ORDER BY e.timestamp DESC,e.file_id DESC,e.line_no DESC LIMIT 1",
        (scope, active["timestamp"]),
    ).fetchone()
    if selection is None and latest_ship is not None:
        facts = receive(latest_ship)["data"]
        wanted_id = _integer(facts.get("ShipID"))
        if wanted_id is None:
            wanted_id = _integer(facts.get("NewShipID"))
    seeks = 0
    ids.sort(key=lambda row: (row[0] != wanted_id, row[0]))
    # Most ships never had a loadout in most journal files. Rule those pairs
    # out in one read, keeping the same interval order and historical budget.
    files = conn.execute(
        "SELECT DISTINCT fleet_ship_id,file_id FROM journal_events WHERE commander_scope=?"
        " AND event='Loadout' AND fleet_ship_id IS NOT NULL LIMIT ?",
        (scope, MAX_CHANGES + 1),
    ).fetchall()
    loadout_files = {(row[0], row[1]) for row in files} if len(files) <= MAX_CHANGES else None
    for identity_row in ids:
        identity = identity_row[0]
        latest = list(
            conn.execute(
                projection + " WHERE e.commander_scope=? AND e.event='Loadout' AND e.fleet_ship_id=?"
                " ORDER BY e.timestamp DESC,e.file_id DESC,e.line_no DESC LIMIT 2",
                (scope, identity),
            )
        )
        collect(latest[:1])
        if (
            len(latest) == 2
            and latest[0]["timestamp"] == latest[1]["timestamp"]
            and latest[0]["file_id"] != latest[1]["file_id"]
        ):
            return _empty(now, "native_order_ambiguous", collection)
        for interval in intervals:
            seeks += 1
            if seeks > MAX_CHANGES:
                historical_partial = True
                break
            begin, end = interval["begin"], interval["end"]
            if loadout_files is not None and (identity, begin["file_id"]) not in loadout_files:
                continue
            where = (
                " WHERE e.commander_scope=? AND e.event='Loadout' AND e.fleet_ship_id=? AND e.file_id=? AND e.line_no>?"
            )
            params = [scope, identity, begin["file_id"], begin["line_no"]]
            if end is not None:
                if end["file_id"] == begin["file_id"]:
                    where += " AND e.line_no<?"
                    params.append(end["line_no"])
                else:
                    where += " AND e.timestamp<?"
                    params.append(end["timestamp"])
            rows = list(conn.execute(projection + where + " ORDER BY e.timestamp DESC,e.line_no DESC LIMIT 1", params))
            if rows:
                collect(rows)
                break
        if identity == wanted_id and reference_history:
            references = list(
                conn.execute(
                    projection
                    + " WHERE e.commander_scope=? AND e.event='Loadout' AND e.fleet_ship_id=? AND e.timestamp>=?"
                    " ORDER BY e.timestamp DESC,e.file_id DESC,e.line_no DESC LIMIT ?",
                    (scope, identity, floor, MAX_REFERENCE_LOADOUTS + 1),
                )
            )
            if len(references) > MAX_REFERENCE_LOADOUTS:
                historical_partial = True
            collect(references[:MAX_REFERENCE_LOADOUTS])
    if len(metadata_by_id) > MAX_CHANGES + MAX_SHIPS + MAX_REFERENCE_LOADOUTS + 100:
        return _empty(now, "read_budget_exceeded", collection)
    events = [receive(meta) for meta in metadata_by_id.values()]
    events.sort(key=_order)
    reasons = ["historical_loadouts_partial"] if historical_partial else []
    for left, right in zip(events, events[1:], strict=False):
        if _order(left)[0] == _order(right)[0] and left["file_id"] != right["file_id"]:
            return _empty(now, "native_order_ambiguous", collection)
    ships: dict[int, dict[str, Any]] = {}
    configurations: dict[tuple[Any, ...], tuple[dict[str, Any], dict[str, Any]]] = {}
    exact_configurations: dict[tuple[Any, ...], tuple[dict[str, Any], dict[str, Any]]] = {}
    admitted: dict[tuple[Any, ...], list[int]] = {}
    mode = None
    current_id = None
    save_boundary = "observed_history"
    inventory_at = None
    inventory_complete = False
    startup_file = None
    awaiting_mode: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def ship_for(identity: int) -> dict[str, Any]:
        if identity not in ships:
            ships[identity] = _new_ship(collection, scope, identity, save_boundary)
        return ships[identity]

    def receive_loadout(ship: dict[str, Any], row: dict[str, Any], data: dict[str, Any]) -> None:
        ship["model"] = _text(data.get("Ship")) or ship["model"]
        ship["name"] = _text(data.get("ShipName")) or ship["name"]
        ship["ident"] = _text(data.get("ShipIdent")) or ship["ident"]
        ship.update(ownership="observed", at=row["timestamp"], loadout_ref=_reference(row), status="received")
        configurations[ship["key"]] = (row, data)
        source = tuple(_reference(row)[name] for name in ("file_name", "line_no", "timestamp", "sha256"))
        if source in requested_sources:
            exact_configurations[(ship["key"], source)] = (row, data)
        admitted.setdefault(ship["key"], []).append(row["event_id"])

    for row in events:
        data, kind = row["data"], row["event"]
        if kind in ("ClearSavedGame", "NewCommander"):
            ships.clear()
            configurations.clear()
            exact_configurations.clear()
            admitted.clear()
            save_boundary = _token(row)
            current_id = mode = inventory_at = None
            inventory_complete = False
            awaiting_mode.clear()
        if kind == "LoadGame":
            mode = None
            current_id = startup_ship_id(data)
            startup_file = row["file_id"]
            awaiting_mode.clear()
        elif kind == "GameModeChange":
            mode = data.get("GameMode") if data.get("GameMode") in ("MainGame", "Operation") else None
            if mode == "MainGame" and row["file_id"] == startup_file:
                for pending_row, pending_data in awaiting_mode:
                    identity = _integer(pending_data.get("ShipID"))
                    if identity is not None and pending_row["file_id"] == startup_file:
                        receive_loadout(ship_for(identity), pending_row, pending_data)
            awaiting_mode.clear()
        if kind in ("ShipyardNew", "ShipyardSwap", "Loadout"):
            identity = _integer(data.get("NewShipID") if kind == "ShipyardNew" else data.get("ShipID"))
            current_id = identity
            if identity is not None:
                if kind == "ShipyardNew":
                    ships[identity] = _new_ship(collection, scope, identity, _token(row))
                elif kind == "Loadout" and ships.get(identity, {}).get("ownership") == "sold":
                    ships[identity] = _new_ship(collection, scope, identity, _token(row))
                ship = ship_for(identity)
                if kind != "Loadout":
                    ship["model"] = _text(data.get("Ship") or data.get("ShipType")) or ship["model"]
                if kind == "Loadout":
                    modules = data.get("Modules")
                    if mode == "MainGame" and isinstance(modules, list) and len(modules) <= MAX_MODULES:
                        receive_loadout(ship, row, data)
                    elif (
                        mode is None
                        and row["file_id"] == startup_file
                        and isinstance(modules, list)
                        and len(modules) <= MAX_MODULES
                    ):
                        awaiting_mode.append((row, data))
                    elif isinstance(modules, list) and len(modules) > MAX_MODULES:
                        reasons.append("read_budget_exceeded")
        if kind == "StoredShips":
            entries = []
            valid = True
            for name in ("ShipsHere", "ShipsRemote"):
                values = data.get(name)
                if not isinstance(values, list):
                    valid = False
                else:
                    entries.extend(values)
            if len(entries) > MAX_SHIPS:
                raise ValueError("read_budget_exceeded")
            seen = set()
            for entry in entries:
                identity = _integer(entry.get("ShipID")) if isinstance(entry, dict) else None
                if identity is None or identity in seen:
                    valid = False
                    continue
                seen.add(identity)
                if ships.get(identity, {}).get("ownership") == "sold":
                    ships[identity] = _new_ship(collection, scope, identity, _token(row))
                ship = ship_for(identity)
                ship.update(ownership="stored", location=deepcopy(entry), location_at=row["timestamp"])
                ship["model"] = _text(entry.get("ShipType")) or ship["model"]
                ship["name"] = _text(entry.get("Name")) or ship["name"]
            if valid:
                for identity, ship in ships.items():
                    if identity not in seen and identity != current_id and ship["ownership"] != "sold":
                        ship["ownership"] = "unconfirmed"
            else:
                reasons.append("inventory_partial")
            inventory_at, inventory_complete = row["timestamp"], valid
        if kind in ("ShipyardBuy", "ShipyardSwap", "ShipyardSell", "SellShipOnRebuy"):
            sold = _integer(data.get("SellShipId") if kind == "SellShipOnRebuy" else data.get("SellShipID"))
            if sold is not None:
                ship_for(sold)["ownership"] = "sold"
            stored_id = _integer(data.get("StoreShipID"))
            if stored_id is not None:
                ship_for(stored_id)["ownership"] = "stored"
        if kind == "SetUserShipName":
            identity = _integer(data.get("ShipID"))
            if identity is not None:
                ship = ship_for(identity)
                ship["name"] = _text(data.get("UserShipName")) or ship["name"]
                ship["ident"] = _text(data.get("UserShipId")) or ship["ident"]
        if kind == "ShipyardTransfer":
            identity = _integer(data.get("ShipID"))
            if identity is not None:
                ship_for(identity).update(location=deepcopy(data), location_at=row["timestamp"])
        if kind in ("Died", "Resurrect"):
            current_id = None
    current = ships.get(current_id) if current_id is not None else None
    current_key = current["key"] if current is not None and mode == "MainGame" else None

    vehicles = _launched_vehicles(conn, scope, now, rules, MAX_READ_BYTES - budget[0])
    mining_facts_by_event = {}

    def mining_facts(row: dict, payload: dict) -> dict:
        event = row["event_id"]
        if event not in mining_facts_by_event:
            facts = _mining_equipment(payload, rules)
            launch = vehicles.get(event)
            if launch is not None:
                facts.update(vehicle=launch[0], vehicle_source="LaunchSRV", vehicle_at=launch[1])
            mining_facts_by_event[event] = facts
        return dict(mining_facts_by_event[event])

    def selected_for(wanted: Any, reference: Mapping[str, Any] | None = None) -> dict[str, Any]:
        key = tuple(wanted) if isinstance(wanted, tuple | list) else current_key if wanted is None else None
        chosen = next((ship for ship in ships.values() if ship["key"] == key), None)
        selected = {
            "status": "unavailable",
            "reasons": ["selection_unavailable"],
            "selection_key": key,
            "is_current": key is not None and key == current_key,
            "ship": deepcopy(chosen),
            "loadout_ref": None,
            "payload": None,
            "capacity": None,
            "maximum_jump_range": None,
            "weapon_profile": None,
            "travel_signature": None,
            "at": None,
            "revision": None,
            "admissible_loadout_ids": (),
        }
        source = (
            None
            if reference is None
            else tuple(reference[name] for name in ("file_name", "line_no", "timestamp", "sha256"))
        )
        if chosen is not None and chosen["ownership"] != "sold":
            received = configurations.get(key) if source is None else exact_configurations.get((key, source))
            if received is None:
                reason = (
                    "reference_unavailable"
                    if source is not None and source not in requested_sources
                    else "equipment_unknown"
                )
                selected.update(status="unknown", reasons=[reason])
            else:
                row, payload = received
                selected.update(
                    status="received",
                    reasons=[],
                    loadout_ref=_reference(row),
                    payload=deepcopy(payload),
                    mining_equipment=mining_facts(row, payload),
                    capacity=_integer(payload.get("CargoCapacity")),
                    maximum_jump_range=_real(payload.get("MaxJumpRange")),
                    weapon_profile=profile_from_loadout(
                        payload, rules.combat, source_event_id=row["event_id"], at=row["timestamp"]
                    ),
                    travel_signature=travel_signature(payload),
                    configuration_signature=configuration_signature(payload),
                    at=row["timestamp"],
                    revision=(*chosen["key"], _reference(row)["sha256"]),
                    admissible_loadout_ids=tuple(admitted.get(chosen["key"], ())),
                )
                if reference is not None:
                    selected["ship"].update(at=row["timestamp"], loadout_ref=_reference(row))
        selected["reference_coverage"] = {
            "window_start": floor,
            "max_loadouts": MAX_REFERENCE_LOADOUTS,
            "complete": not historical_partial,
        }
        return selected

    selected = selected_for(selection)
    visible = sorted(ships.values(), key=lambda ship: (ship["name"] or ship["model"] or "", ship["ship_id"]))
    mining_ships = []
    visible = [dict(ship) for ship in visible]
    for ship in visible:
        if ship["ownership"] == "sold":
            continue
        latest = configurations.get(ship["key"])
        if latest is not None:
            ship["mining_equipment"] = mining_facts(*latest)
        mining_ships.append(
            {
                key: ship.get(key)
                for key in (
                    "key",
                    "model",
                    "name",
                    "ident",
                    "ownership",
                    "loadout_ref",
                    "mining_equipment",
                    "location_at",
                )
            }
        )
    complete = inventory_complete and not any(reason != "historical_loadouts_partial" for reason in reasons)
    revision = hashlib.sha256(
        json.dumps([(row["event_id"], _reference(row)["sha256"]) for row in events]).encode()
    ).hexdigest()
    result = {
        "status": "received",
        "complete": complete,
        "reasons": list(dict.fromkeys(reasons)),
        "dataset_id": collection,
        "commander_scope": scope,
        "mode": mode,
        "current_key": current_key,
        "inventory_at": inventory_at,
        "computed_at": now.isoformat(),
        "revision": revision,
        "ships": deepcopy(visible[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]),
        "ship_count": len(visible),
        "mining_ships": tuple(mining_ships),
        "selected": selected,
    }
    if requests:
        result["selections"] = tuple(selected_for(key, reference) for key, reference in requests)
    return result


def load(
    conn: sqlite3.Connection,
    rules: Any,
    now: datetime,
    selection: Any = None,
    *,
    page: int = 0,
    reference_history: bool = True,
) -> dict[str, Any]:
    """Receive a coherent bounded fleet without opening files, writing or consulting a clock."""
    if type(page) is not int or page < 0:
        raise ValueError("page")
    if type(reference_history) is not bool:
        raise ValueError("reference_history")
    for attempt in range(2):
        before = conn.execute("PRAGMA data_version").fetchone()[0]
        try:
            result = _read(conn, rules, now, selection, page, reference_history=reference_history)
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
            reason = (
                "read_budget_exceeded"
                if isinstance(exc, ValueError) and exc.args == ("read_budget_exceeded",)
                else "invalid_native_evidence"
            )
            return _empty(now, reason)
        if conn.execute("PRAGMA data_version").fetchone()[0] == before:
            return result
        if attempt:
            return _empty(now, "source_changed")
    return _empty(now, "source_changed")


def resolve(snapshot: Mapping[str, Any], selection: Any = None) -> dict[str, Any]:
    """Resolve only the choice already admitted by load; never hide another reader."""
    selected = snapshot.get("selected")
    key = (
        tuple(selection)
        if isinstance(selection, tuple | list)
        else snapshot.get("current_key")
        if selection is None
        else None
    )
    if isinstance(selected, Mapping) and selected.get("selection_key") == key:
        return deepcopy(dict(selected))
    return {
        "status": "unknown",
        "reasons": ["selection_not_loaded"],
        "selection_key": key,
        "is_current": False,
        "ship": None,
        "payload": None,
        "admissible_loadout_ids": (),
    }


def _refused_selection(selection: Any, reason: str) -> dict[str, Any]:
    return {
        "status": "unknown",
        "reasons": [reason],
        "selection_key": selection,
        "is_current": False,
        "ship": None,
        "payload": None,
        "loadout_ref": None,
        "capacity": None,
        "maximum_jump_range": None,
        "weapon_profile": None,
        "travel_signature": None,
        "at": None,
        "revision": None,
        "admissible_loadout_ids": (),
    }


def _valid_request(selection: Any, reference: Any) -> bool:
    if selection is None:
        return reference is None
    if (
        type(selection) not in (tuple, list)
        or len(selection) != 4
        or not all(type(selection[index]) is str and selection[index] for index in (0, 1, 3))
        or type(selection[2]) is not int
        or selection[2] < 0
    ):
        return False
    if reference is None:
        return True
    return not (
        not isinstance(reference, Mapping)
        or set(reference) != {"event_id", "file_name", "line_no", "timestamp", "sha256"}
        or type(reference.get("line_no")) is not int
        or reference["line_no"] < 1
        or not all(
            type(reference.get(name)) is str and 0 < len(reference[name]) <= 4096 for name in ("file_name", "timestamp")
        )
        or type(reference.get("sha256")) is not str
        or len(reference["sha256"]) != 64
        or any(char not in "0123456789abcdef" for char in reference["sha256"])
        or not (reference.get("event_id") is None or type(reference["event_id"]) is int and reference["event_id"] >= 0)
    )


def load_many(
    conn: sqlite3.Connection,
    rules: Any,
    now: datetime,
    requests: tuple[tuple[Any, Mapping[str, Any] | None], ...],
    *,
    inventory_current: bool = False,
) -> dict[str, Any]:
    """Receive up to five latest/pinned choices in one bounded native pass.

    All requests share the 32 MiB payload budget and one source-version
    admission. Exact source lookups are deduplicated; no reader runs at paint.
    """
    if type(requests) not in (tuple, list) or not 1 <= len(requests) <= MAX_ROLE_SELECTIONS:
        raise ValueError("selection_budget_exceeded")
    if any(type(item) not in (tuple, list) or len(item) != 2 or not _valid_request(*item) for item in requests):
        raise ValueError("invalid_reference")
    requests = tuple(
        (tuple(key) if key is not None else None, dict(reference) if reference is not None else None)
        for key, reference in requests
    )

    def refused(reason: str) -> dict[str, Any]:
        return {
            "snapshot": _empty(now, reason),
            "selections": tuple(_refused_selection(key, reason) for key, _ in requests),
        }

    for attempt in range(2):
        before = conn.execute("PRAGMA data_version").fetchone()[0]
        try:
            snapshot = _read(conn, rules, now, None if inventory_current else requests[0][0], 0, requests)
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
            reason = (
                "read_budget_exceeded"
                if isinstance(exc, ValueError) and exc.args == ("read_budget_exceeded",)
                else "invalid_native_evidence"
            )
            return refused(reason)
        if conn.execute("PRAGMA data_version").fetchone()[0] == before:
            selections = snapshot.pop("selections", None)
            if selections is None:
                return {
                    "snapshot": snapshot,
                    "selections": tuple(_refused_selection(key, snapshot["reasons"][0]) for key, _ in requests),
                }
            return {"snapshot": snapshot, "selections": selections}
        if attempt:
            return refused("source_changed")
    return refused("source_changed")


def load_reference(
    conn: sqlite3.Connection,
    rules: Any,
    now: datetime,
    selection: Any,
    reference: Mapping[str, Any],
) -> dict[str, Any]:
    """Receive one exact dated outfit, never an event-id-only or latest fallback."""
    if selection is None or reference is None or not _valid_request(selection, reference):
        return _refused_selection(selection, "invalid_reference")
    return load_many(conn, rules, now, ((selection, reference),))["selections"][0]
