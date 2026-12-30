# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, coherent read-only facts for the local mineral search.

The caller supplies a read-only SQLite connection. Tables are read in grouped
chunks, then the ground owner projects each body from the collected facts.
No sales, merit ranking or journal replay participates in this search.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

from emerit import ground, trials
from emerit.candidates import is_belt, ring_key
from emerit.mineral_search import Context, Reference, Request, Result, SearchFailure, Site, compare, number
from emerit.rules import GameRules, normalize_body_class, normalize_reserve, normalize_ring_class
from emerit.storage import repo

MAX_SYSTEMS = 5000
MAX_ROWS = 100_000
MAX_BYTES = 32 * 1024 * 1024
MAX_GROUND_BODY = 1000
CHUNK = 256
# Technical values written by the trials owner, independent of interface prose.
OPEN_SESSION_REASON = "en cours"
GROUND_RETURN_REASON = "retour à bord"


class _Budget:
    def __init__(self, cancel: Event | None) -> None:
        self.rows = 0
        self.bytes = 0
        self.cancel = cancel
        self.digest = hashlib.sha256()

    def check(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise SearchFailure("cancelled")

    def keep(self, row: dict[str, Any]) -> None:
        self.check()
        self.rows += 1
        encoded = json.dumps(row, sort_keys=True, ensure_ascii=True).encode()
        self.bytes += len(encoded)
        if self.rows > MAX_ROWS or self.bytes > MAX_BYTES:
            raise SearchFailure("budget_exceeded")
        self.digest.update(encoded)


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else default
    except (ValueError, TypeError):
        return default


def _coordinates(row: Any) -> tuple[float, float, float] | None:
    values = tuple(row[key] for key in ("x", "y", "z"))
    return (
        tuple(float(value) for value in values)
        if all(
            isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) for value in values
        )
        else None
    )


def _read_table(
    conn: sqlite3.Connection, table: str, columns: str, addresses: tuple[int, ...], budget: _Budget
) -> list[dict[str, Any]]:
    """Identifiers are internal constants; values and the sentinel limit are bound."""
    rows = []
    condition, parameters = "", ()
    if table in {"ground_samples", "mining_sessions"}:
        sessions = table == "mining_sessions"
        admitted, parameters = repo.ground_evidence_filter(conn, sessions=sessions)
        condition = f" AND (vehicle IS NULL OR ({admitted}))" if sessions else f" AND {admitted}"
    for start in range(0, len(addresses), CHUNK):
        budget.check()
        chunk = addresses[start : start + CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        cursor = conn.execute(
            f"SELECT {columns} FROM {table} WHERE system_address IN ({placeholders}){condition} LIMIT ?",
            (*chunk, *parameters, MAX_ROWS - budget.rows + 1),
        )
        for raw in cursor:
            row = dict(raw)
            budget.keep(row)
            rows.append(row)
    return rows


def _moment(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, AttributeError, TypeError):
        return None


def _action_bounds(
    conn: sqlite3.Connection, sessions: list[dict[str, Any]], commodity: str, budget: _Budget
) -> dict[int, tuple[dict[str, Any], dict[str, Any]]]:
    """Project native timing only within owner sessions; never replay their contents."""
    intervals: dict[int, tuple[dict[str, Any], datetime, datetime]] = {}
    groups: dict[int, list[tuple[datetime, datetime, int]]] = defaultdict(list)
    for row in sessions:
        if row["vehicle"]:
            continue
        begin, end = _moment(row["started_at"]), _moment(row["ended_at"])
        if begin is None or end is None or end < begin:
            continue
        identifier = int(row["session_id"])
        begin, end = begin.replace(microsecond=0), end.replace(microsecond=0)
        intervals[identifier] = (row, begin, end)
        groups[int(row["system_address"])].append((begin, end, identifier))
    ambiguous = set()
    for values in groups.values():
        previous = None
        for value in sorted(values):
            if previous is not None and value[0] <= previous[1]:
                ambiguous.update((previous[2], value[2]))
            if previous is None or value[1] > previous[1]:
                previous = value
    selected = []
    for identifier, (row, begin, end) in intervals.items():
        target = _json(row["refined"], {})
        if (
            identifier not in ambiguous
            and isinstance(target, dict)
            and number(target.get(commodity), positive=True) is not None
        ):
            selected.append(
                (
                    identifier,
                    int(row["system_address"]),
                    begin.strftime("%Y-%m-%dT%H:%M:%S"),
                    (end + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S"),
                )
            )
    events_by_session: dict[int, list[dict[str, Any]]] = defaultdict(list)
    kinds = tuple(sorted(trials.MINING_EVENTS))
    kind_slots = ",".join("?" for _ in kinds)
    for start in range(0, len(selected), CHUNK):
        budget.check()
        chunk = selected[start : start + CHUNK]
        slots = ",".join("(?,?,?,?)" for _ in chunk)
        query = (
            f"WITH intervals(session_id, system_address, first_second, after_last_second) AS (VALUES {slots})"
            " SELECT i.session_id, e.event_id, e.timestamp, e.event, e.body_id"
            " FROM intervals i JOIN journal_events e ON e.system_address = i.system_address"
            " AND e.timestamp >= i.first_second AND e.timestamp < i.after_last_second"
            f" WHERE (e.event IN ({kind_slots}) OR e.event = 'SupercruiseExit') LIMIT ?"
        )
        values = tuple(value for row in chunk for value in row)
        for raw in conn.execute(query, (*values, *kinds, MAX_ROWS - budget.rows + 1)):
            row = dict(raw)
            budget.keep(row)
            events_by_session[int(row["session_id"])].append(row)
    result = {}
    for identifier, events in events_by_session.items():
        budget.check()
        owner, begin, end = intervals[identifier]
        parsed = [
            (moment, int(event["event_id"]), event)
            for event in events
            if (moment := _moment(event["timestamp"])) is not None
        ]
        parsed.sort(key=lambda entry: (entry[0], entry[1]))
        anchors = [
            entry
            for entry in parsed
            if entry[2]["event"] == "SupercruiseExit"
            and owner["body_id"] is not None
            and entry[2]["body_id"] == owner["body_id"]
            and entry[0].replace(microsecond=0) == begin
        ]
        if len(anchors) > 1:
            continue
        anchor = anchors[0][:2] if anchors else None
        actions = [
            entry
            for entry in parsed
            if entry[2]["event"] in trials.MINING_EVENTS
            and begin <= entry[0] < end + timedelta(seconds=1)
            and (anchor is None or entry[:2] >= anchor)
        ]
        if not actions or actions[-1][0].replace(microsecond=0) != end:
            continue
        # Without an arrival anchor, the first owner's second cannot distinguish
        # a preceding action from a directly resumed session at subsecond precision.
        if anchor is None and actions[0][0].replace(microsecond=0) == begin:
            continue
        if sum(entry[2]["event"] == "MiningRefined" for entry in actions) != owner["tons"]:
            continue
        result[identifier] = (actions[0][2], actions[-1][2])
    return result


def read(
    conn: sqlite3.Connection,
    request: Request,
    context: Context,
    rules: GameRules,
    *,
    received_at: str,
    cancel: Event | None = None,
) -> Result:
    """Return all admitted local facts or refuse; never rank a truncated subset."""
    request.checked(rules)
    active = context.methods if request.method == "configured" else context.methods & {request.method}
    if not active:
        raise SearchFailure(
            "role_methods_inactive"
            if context.ring_context is not None or context.ground_context is not None
            else "methods_inactive"
        )
    budget = _Budget(cancel)
    conn.set_progress_handler(lambda: int(cancel is not None and cancel.is_set()), 5000)
    conn.execute("SAVEPOINT mineral_search_read")
    try:
        return _snapshot(conn, request, context, rules, received_at, budget)
    except sqlite3.OperationalError:
        budget.check()
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.execute("RELEASE mineral_search_read")


def _snapshot(
    conn: sqlite3.Connection, request: Request, context: Context, rules: GameRules, received_at: str, budget: _Budget
) -> Result:
    center_rows = conn.execute(
        "SELECT system_address, name, x, y, z FROM systems WHERE name = ? COLLATE NOCASE LIMIT 2",
        (request.center.strip(),),
    ).fetchall()
    if len(center_rows) != 1 or (center := _coordinates(center_rows[0])) is None:
        raise SearchFailure("center_unknown")
    x, y, z = center
    r = request.radius
    raw_systems = conn.execute(
        "SELECT system_address, name, x, y, z, last_seen_at FROM systems"
        " WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ? AND z BETWEEN ? AND ?"
        " AND (x-?)*(x-?) + (y-?)*(y-?) + (z-?)*(z-?) <= ? LIMIT ?",
        (x - r, x + r, y - r, y + r, z - r, z + r, x, x, y, y, z, z, r * r, MAX_SYSTEMS + 1),
    ).fetchall()
    if len(raw_systems) > MAX_SYSTEMS:
        raise SearchFailure("budget_exceeded")
    systems = {}
    for raw in raw_systems:
        row = dict(raw)
        if (point := _coordinates(row)) is None or not row["name"]:
            continue
        distance = math.dist(center, point)
        if distance <= r:
            budget.keep(row)
            systems[int(row["system_address"])] = (str(row["name"]), distance)
    addresses = tuple(sorted(systems))
    tables = {
        "body_rings": "system_address, body_id, body_name, reserve_level, rings, distance_ls, observed_at, source",
        "ring_signals": "system_address, body_id, body_name, signals, observed_at, source",
        "bodies": (
            "system_address, body_id, body_name, body_class, planet_class, landable, distance_ls, "
            "mining_locations, observed_at, source"
        ),
        "ground_spots": (
            "id, system_address, body_name, number, latitude, longitude, deposits, state, updated_at, source"
        ),
        "ground_deposits": (
            "id, system_address, body_name, spot_id, latitude, longitude, radius, commodity, source, state, "
            "created_at, updated_at, capture_separate"
        ),
        "ground_samples": ("system_address, at, reason, body_name, latitude, longitude, commodity, tonnes, radius"),
        "ground_sorties": "system_address, launched_at, body_name, number, ended_at, spot_id",
        "ground_letters": "system_address, body_name, home, letter, anchor, given_at",
        "mining_sessions": (
            "session_id, system_address, body_id, body_name, started_at, ended_at, end_reason, duration_s, "
            "tons, refined, tools, vehicle, rigs"
        ),
    }
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 82:
        tables["ground_samples"] += ", ordinal, commander_scope, body_id, mineral_tonnes"
    intervals_available = version >= 61
    if intervals_available:
        tables["ground_samples"] += ", sortie_interval"
        tables["ground_deposits"] += ", sortie_interval"
    rows = {table: _read_table(conn, table, columns, addresses, budget) for table, columns in tables.items()}
    if intervals_available and rows["ground_sorties"]:
        parents = {r["launched_at"]: r for r in rows["ground_sorties"]}
        intervals = _read_table(
            conn,
            "ground_sortie_resumptions r JOIN ground_sorties g USING (launched_at)",
            "launched_at,resumed_at,r.ended_at",
            addresses,
            budget,
        )
        for interval in intervals:
            parents[interval["launched_at"]].setdefault("resumptions", []).append(
                (interval["resumed_at"], interval["ended_at"])
            )
    if context.ring_context is None and context.ground_context is None:
        # The absent-document path retains the previous physical metadata
        # adapter. Received role contexts already own every value, including
        # explicit unknowns, so the current ship must not overwrite them.
        meta = dict(
            conn.execute(
                "SELECT key, CASE WHEN length(value) <= 4096 THEN value END FROM meta WHERE key IN (?, ?, ?)",
                (repo.TOOLS_META_KEY, repo.SHIP_META_KEY, repo.CARGO_CAPACITY_META_KEY),
            )
        )
        loadout = conn.execute(
            "SELECT timestamp FROM journal_events WHERE event = 'Loadout'"
            " ORDER BY timestamp DESC, event_id DESC LIMIT 1"
        ).fetchone()
        vehicle = conn.execute(
            "SELECT timestamp, CASE WHEN length(payload) <= ? THEN CASE WHEN json_valid(payload) "
            "THEN json_extract(payload, '$.SRVType') END END AS vehicle FROM journal_events "
            "WHERE event = 'LaunchSRV' ORDER BY timestamp DESC, event_id DESC LIMIT 1",
            (MAX_BYTES,),
        ).fetchone()
        vehicle_key = str(vehicle["vehicle"]).lower() if vehicle and vehicle["vehicle"] else None
        if vehicle_key not in rules.rhino.vehicles:
            vehicle_key = None
        capacity = context.capacity
        if capacity is None:
            try:
                capacity = int(meta.get(repo.CARGO_CAPACITY_META_KEY) or "")
            except ValueError:
                capacity = None
        context = replace(
            context,
            capacity=capacity if number(capacity) is not None else None,
            capacity_source=context.capacity_source
            if context.capacity is not None
            else "loadout"
            if number(capacity) is not None
            else "unknown",
            tools=meta.get(repo.TOOLS_META_KEY) or None,
            ship=meta.get(repo.SHIP_META_KEY) or None,
            loadout_at=str(loadout[0]) if loadout else None,
            vehicle=vehicle_key,
            vehicle_at=str(vehicle["timestamp"]) if vehicle else None,
            rig_limit=rules.rhino.max_rigs,
        )
    budget.keep({"context": context.key})
    action_bounds = _action_bounds(conn, rows["mining_sessions"], request.commodity, budget)
    references = []
    native_site_names: dict[tuple[int, str, str], tuple[str, int, str]] = {}
    for row in rows["mining_sessions"]:
        target = _json(row["refined"], {})
        if not isinstance(target, dict) or number(target.get(request.commodity), positive=True) is None:
            continue
        address = int(row["system_address"])
        system = systems[address][0]
        ground_session = bool(row["vehicle"])
        kind = "ground" if ground_session else "ring"
        name = str(row["body_name"] or "") if ground_session else ring_key(row["body_name"], system)
        if not name:
            continue
        identity = (address, name, kind)
        native_name = (str(row["ended_at"]), int(row["session_id"]), str(row["body_name"]))
        native_site_names[identity] = max(native_site_names.get(identity, native_name), native_name)
        owner_begin, owner_end = _moment(row["started_at"]), _moment(row["ended_at"])
        elapsed = (
            (owner_end - owner_begin).total_seconds() if owner_begin is not None and owner_end is not None else None
        )
        duration = number(row["duration_s"])
        if elapsed is None or elapsed < 0 or duration is None or abs(elapsed - duration) >= 1:
            duration = None
        complete = bool(duration is not None and duration > 0 and row["end_reason"] != OPEN_SESSION_REASON)
        if ground_session:
            complete = complete and row["end_reason"] == GROUND_RETURN_REASON
        begin_at, end_at = str(row["started_at"]), str(row["ended_at"])
        first_id = last_id = None
        if not ground_session:
            native = action_bounds.get(int(row["session_id"]))
            if native is None:
                complete = False
                duration = None
            else:
                first, last = native
                begin_at, end_at = str(first["timestamp"]), str(last["timestamp"])
                first_id, last_id = int(first["event_id"]), int(last["event_id"])
                duration = (_moment(end_at) - _moment(begin_at)).total_seconds()
                complete = complete and duration > 0
        references.append(
            Reference(
                int(row["session_id"]),
                address,
                name,
                kind,
                float(target[request.commodity]),
                duration,
                row["tools"],
                frozenset({"planetary"}) if ground_session else rules.tool_methods(row["tools"]),
                begin_at,
                end_at,
                complete,
                str(row["vehicle"]) if ground_session else None,
                row["rigs"],
                owner_started_at=str(row["started_at"]),
                owner_ended_at=str(row["ended_at"]),
                first_event_id=first_id,
                last_event_id=last_id,
            )
        )
    mined = {(ref.address, ref.site, ref.kind) for ref in references}
    sites = _ring_sites(rows, systems, request, rules, mined)
    sites.extend(_ground_sites(rows, systems, request, rules, budget))
    known_sites = {(site.address, site.name, site.kind) for site in sites}
    historical: dict[tuple[int, str, str], list[Reference]] = defaultdict(list)
    for reference in references:
        if (reference.address, reference.site, reference.kind) not in known_sites:
            historical[(reference.address, reference.site, reference.kind)].append(reference)
    for (address, name, kind), values in sorted(historical.items()):
        system, distance = systems[address]
        methods = frozenset().union(*(reference.methods for reference in values))
        facts = [("historical_site_without_scan", "")]
        if kind == "ring":
            facts.append(("ring_name", native_site_names[(address, name, kind)][2]))
        sites.append(
            Site(
                address,
                system,
                distance,
                name,
                kind,
                None,
                methods,
                "observed",
                "unknown",
                max((reference.ended_at for reference in values), default=None),
                "journal",
                facts=tuple(facts),
            )
        )
    budget.check()
    result = compare(
        request,
        context,
        tuple(sites),
        tuple(references),
        system_count=len(systems),
        received_at=received_at,
        data_key=budget.digest.hexdigest(),
        rules=rules,
    )
    budget.check()
    return result


def _ring_sites(
    rows: dict[str, list[dict[str, Any]]],
    systems: dict[int, tuple[str, float]],
    request: Request,
    rules: GameRules,
    mined: set[tuple[int, str, str]],
) -> list[Site]:
    signals = {}
    for row in rows["ring_signals"]:
        key = ring_key(row["body_name"], systems[int(row["system_address"])][0])
        signals[(int(row["system_address"]), key)] = row
    sites = []
    for body in rows["body_rings"]:
        address = int(body["system_address"])
        system, distance = systems[address]
        rings = _json(body["rings"], [])
        for ring in rings if isinstance(rings, list) else []:
            if not isinstance(ring, dict) or is_belt(ring.get("name")):
                continue
            key = ring_key(ring.get("name"), system)
            if not key:
                continue
            cls = normalize_ring_class(ring.get("class") or ring.get("ring_class"))
            table = rules.asteroid.get(request.commodity, {})
            configured = (
                frozenset(table.get(cls, ()))
                if cls is not None
                else frozenset(method for values in table.values() for method in values)
            )
            own = signals.get((address, key))
            payload = _json(own["signals"], {}) if own else None
            hotspot = (
                number(payload.get(request.commodity), positive=True) is not None if isinstance(payload, dict) else None
            )
            evidence = (address, key, "ring") in mined
            availability = (
                "observed"
                if evidence or hotspot
                else "possible"
                if configured
                else "unknown"
                if cls is None
                else "incompatible"
            )
            facts = [("ring_name", str(ring.get("name") or key)), ("body_id", str(body["body_id"]))]
            parent = key.rsplit(" ", 1)[0]
            if own is None and (address, parent) in signals:
                facts.append(("body_hotspots_unassigned", str(signals[(address, parent)]["observed_at"])))
            if own is not None:
                facts.extend((("signal_at", str(own["observed_at"])), ("signal_source", str(own["source"]))))
            sites.append(
                Site(
                    address,
                    system,
                    distance,
                    key,
                    "ring",
                    cls,
                    configured,
                    availability,
                    "historical" if evidence else "unknown",
                    str(body["observed_at"]),
                    str(body["source"]),
                    number(body["distance_ls"]),
                    hotspot,
                    normalize_reserve(body["reserve_level"]),
                    tuple(facts),
                )
            )
    return sites


def _ground_sites(
    rows: dict[str, list[dict[str, Any]]],
    systems: dict[int, tuple[str, float]],
    request: Request,
    rules: GameRules,
    budget: _Budget,
) -> list[Site]:
    grouped: dict[tuple[int, str], dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))
    adapters = {
        "ground_spots": ground.spot_from_row,
        "ground_samples": ground.sample_from_row,
        "ground_deposits": ground.ground_deposit_from_row,
        "ground_sorties": ground.sortie_from_row,
        "ground_letters": ground.letter_from_row,
    }
    for table, adapter in adapters.items():
        for row in rows[table]:
            key = (int(row["system_address"]), str(row["body_name"]))
            grouped[key][table].append(adapter(row))
    bodies = {(int(row["system_address"]), str(row["body_name"])): row for row in rows["bodies"] if row["body_name"]}
    sites = []
    for key in sorted(set(grouped) | set(bodies)):
        budget.check()
        address, name = key
        body = bodies.get(key, {})
        cls = normalize_body_class(body.get("planet_class") or body.get("body_class"))
        compatible = rules.planetary_compatible(request.commodity, cls)
        raw = grouped[key]
        intervals = sum(len(s.resumptions) for s in raw["ground_sorties"])
        if sum(len(values) for values in raw.values()) + intervals > MAX_GROUND_BODY:
            raise SearchFailure("budget_exceeded")
        projected = ground.body_rows(
            raw["ground_spots"],
            raw["ground_samples"],
            deposits=raw["ground_deposits"],
            sorties=raw["ground_sorties"],
            letters=raw["ground_letters"],
            carried=rules.rhino.max_rigs,
            deposit_reach=rules.rhino.deposit_radius_m,
            sortie_reach=rules.rhino.rig_range_m,
        )
        facts = [("body_id", str(body.get("body_id")))]
        active = False
        unlocated = False
        target_seen = False
        dates = [str(body["observed_at"])] if body.get("observed_at") else []
        for entry in projected:
            children = entry.get("children") or []
            for child in children:
                if child.get("commodity") != request.commodity:
                    if any(ore == request.commodity for ore, _ in (child.get("harvest") or {}).get("commodities", ())):
                        target_seen = unlocated = True
                        facts.append(("unlocated_ore", str(entry.get("key"))))
                    continue
                if ground.is_capture(child):
                    facts.append(("capture_association", str(child.get("key"))))
                    continue
                target_seen = True
                state = child.get("state") or "historical"
                positioned = child.get("latitude") is not None and child.get("longitude") is not None
                active |= state not in ground.STATES and positioned
                unlocated |= not positioned
                facts.append(
                    (
                        "deposit",
                        json.dumps(
                            {
                                "home": entry.get("key"),
                                "number": entry.get("number"),
                                "key": child.get("key"),
                                "letter": child.get("letter"),
                                "state": state,
                                "latitude": child.get("latitude"),
                                "longitude": child.get("longitude"),
                                "at": child.get("updated_at"),
                                "first_at": child.get("first_at"),
                                "source": child["deposit"].source if child.get("deposit") else "harvest",
                            },
                            sort_keys=True,
                        ),
                    )
                )
                if child.get("updated_at"):
                    dates.append(str(child["updated_at"]))
            if not children and any(deposit.commodity == request.commodity for deposit in entry.get("deposits") or []):
                target_seen = True
                unlocated = True
                facts.append(("unlocated_ore", str(entry.get("key"))))
        if compatible is False and not target_seen:
            availability = "incompatible"
        elif active:
            availability = "observed"
        elif compatible is True or target_seen:
            availability = "possible"
        else:
            availability = "unknown"
        if body.get("landable") == 0:
            availability = "incompatible"
        exploitation = "historical" if active else "unlocated" if unlocated else "unknown"
        # Exhaustion applies to children, never to every deposit on the planet.
        if target_seen and not active and not unlocated:
            facts.append(("all_noted_unavailable", ""))
        facts.append(("landable", str(body.get("landable"))))
        if body.get("mining_locations") is not None:
            facts.append(("mining_locations", str(body["mining_locations"])))
        system, distance = systems[address]
        sites.append(
            Site(
                address,
                system,
                distance,
                name,
                "ground",
                cls,
                frozenset({"planetary"}),
                availability,
                exploitation,
                max(dates, default=None),
                str(body.get("source") or "ground"),
                number(body.get("distance_ls")),
                facts=tuple(facts),
            )
        )
    return sites
