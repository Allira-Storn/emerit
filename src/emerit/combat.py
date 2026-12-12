# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Read-only personal combat observations, with explicit coverage and attribution.

Nominal weapon fields describe received equipment. Reward cadence and merits
received during a passage describe observations, never damage or causal bonuses.
"""

from __future__ import annotations

import hashlib
import json
import marshal
import math
import sqlite3
import struct
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from emerit import fleet
from emerit.catalog import LOCAL_COMBAT_SITES, local_combat_site
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.powerplay import activity_for, canonical_power, cycle_id, parse_timestamp, present_powers
from emerit.rules import CombatRules, GameRules
from emerit.ship_weapons import LoadoutDefinitions, profile_from_loadout
from emerit.storage import db
from emerit.trials import AssignmentWatch, is_murder, real_merits

METHOD_VERSION = "combat-v2"
CACHE_OMITTED_PASSAGES = "_cache_omitted_passages"
REWARDS = frozenset({"Bounty", "FactionKillBond", "CapShipBond"})
WING_EVENTS = frozenset({"WingJoin", "WingAdd", "WingLeave"})
CREW_EVENTS = frozenset(
    {
        "JoinACrew",
        "QuitACrew",
        "ChangeCrewRole",
        "CrewMemberJoins",
        "CrewMemberQuits",
        "CrewMemberRoleChange",
        "CrewLaunchFighter",
        "EndCrewSession",
        "KickCrewMember",
    }
)
FIGHTER_EVENTS = frozenset({"LaunchFighter", "DockFighter", "FighterDestroyed", "VehicleSwitch"})
CONTEXT_EVENTS = (
    frozenset(
        {
            "Fileheader",
            "LoadGame",
            "Loadout",
            "ShipyardSwap",
            "ShipyardNew",
            "GameModeChange",
            "Location",
            "FSDJump",
            "CarrierJump",
            "SupercruiseDestinationDrop",
            "SupercruiseEntry",
            "SupercruiseExit",
            "Docked",
            "Undocked",
            "Shutdown",
            "Died",
            "Powerplay",
            "PowerplayJoin",
            "PowerplayLeave",
            "PowerplayDefect",
            "PowerplayRank",
        }
    )
    | WING_EVENTS
    | CREW_EVENTS
    | FIGHTER_EVENTS
)
NONCOMBAT_SOURCES = frozenset(
    {
        "ShipTargeted",
        "DataScanned",
        "HoloscreenHacked",
        "MissionCompleted",
        "MarketSell",
        "PowerplayDeliver",
        "SearchAndRescue",
        "SellExplorationData",
        "MultiSellExplorationData",
        "SellOrganicData",
        "CommunityGoalReward",
        "RedeemVoucher",
        "PowerplayVoucher",
    }
)
EVENTS = CONTEXT_EVENTS | REWARDS | NONCOMBAT_SOURCES | frozenset({"PowerplayMerits", "Synthesis", "CommitCrime"})
SEED_FAMILIES = (
    ("LoadGame",),
    ("Loadout",),
    ("ShipyardSwap", "ShipyardNew"),
    ("GameModeChange",),
    ("Location", "FSDJump", "CarrierJump"),
    ("Docked", "Undocked"),
    ("SupercruiseDestinationDrop",),
    ("SupercruiseEntry", "SupercruiseExit"),
    ("Shutdown", "Died"),
    ("PowerplayJoin", "PowerplayLeave", "PowerplayDefect"),
    tuple(sorted(WING_EVENTS)),
    tuple(sorted(CREW_EVENTS)),
    tuple(sorted(FIGHTER_EVENTS)),
    ("Synthesis",),
)


def _moment(value: datetime | str) -> datetime:
    if isinstance(value, str):
        return parse_timestamp(value)
    return value.replace(tzinfo=UTC).astimezone(UTC) if value.tzinfo is None else value.astimezone(UTC)


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _number(value: Any) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    try:
        return float(value) if value >= 0 and math.isfinite(value) else None
    except (OverflowError, ValueError):
        return None


def _integer(value: Any) -> int | None:
    number = _number(value)
    return (value if isinstance(value, int) else int(number)) if number is not None and number.is_integer() else None


def _utc_key(value: Any) -> str | None:
    """Return a uniform UTC sort key for SQLite without altering stored dates."""
    if not isinstance(value, str):
        return None
    try:
        return parse_timestamp(value).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        return None


# Game journals normally use whole UTC seconds. SQLite can compare these
# without a Python callback for every row in every range, seed and sort.
# Round-trip the calendar date so malformed days still use the ordinary parser.
_SQL_UTC_KEY = """CASE
    WHEN substr(timestamp, 1, 4) BETWEEN '0001' AND '9999'
     AND strftime('%Y-%m-%dT%H:%M:%SZ', timestamp, '+0 seconds') = timestamp COLLATE BINARY
    THEN substr(timestamp, 1, 19) || '.000000+00:00'
    ELSE combat_utc_key(timestamp) END"""


_active_profiles: ContextVar[LoadoutProfiles | None] = ContextVar("combat_loadout_profiles", default=None)


@dataclass(frozen=True, slots=True)
class _CheckedLoadout:
    header: bytes
    profile: bytes

    @property
    def size(self) -> int:
        return len(self.header) + len(self.profile)


@dataclass(frozen=True, slots=True)
class _ClosedHistory:
    context: tuple
    membership: bytes
    begin: datetime
    finish: datetime
    content: bytes
    native_seconds: bool | None = None

    def restore(self, begin, finish, checkpoint):
        result = marshal.loads(self.content, allow_code=False)
        result.update(start=_stamp(begin), end=_stamp(finish), computed_at=_stamp(finish))
        if checkpoint:
            checkpoint()
        return result


class LoadoutProfiles:
    """Keep detached equipment profiles and one shared combat history per engine."""

    max_entries = 2048
    max_bytes = 8 * 1024 * 1024
    max_history_bytes = 16 * 1024 * 1024
    max_timestamp_checks = 250_000

    def __init__(self) -> None:
        self._entries: OrderedDict[tuple[Any, ...], _CheckedLoadout] = OrderedDict()
        self._bytes = 0
        self._history: _ClosedHistory | None = None
        self._lock = threading.Lock()

    @contextmanager
    def using(self) -> Iterator[None]:
        token = _active_profiles.set(self)
        try:
            yield
        finally:
            _active_profiles.reset(token)

    def lookup(
        self, row: Mapping[str, Any], content: bytes, rules: CombatRules
    ) -> tuple[tuple[Any, ...] | None, _CheckedLoadout | None]:
        identity, timestamp = row.get("event_id"), row.get("timestamp")
        if type(identity) is not int or not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64:
            return None, None
        key = (
            identity,
            timestamp,
            hashlib.sha256(content).digest(),
            tuple(rules.weapon_families),
            tuple(rules.nonweapon_families),
        )
        with self._lock:
            stored = self._entries.get(key)
            if stored is not None:
                self._entries.move_to_end(key)
        return key, stored

    def read(
        self,
        row: Mapping[str, Any],
        rules: CombatRules,
        *,
        definitions: LoadoutDefinitions | None = None,
        prepared: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # Keep the immutable entry received by this read even if another visit evicts its key.
        stored = row.get("checked_loadout")
        if stored is not None:
            return json.loads(stored.profile)

        result = prepared
        if result is None:
            result = profile_from_loadout(
                row["ev"], rules, source_event_id=row["event_id"], at=row["timestamp"], definitions=definitions
            )
        key = row.get("loadout_key")
        if key is None:
            return result
        header = {field: value for field, value in row["ev"].items() if field != "Modules"}
        entry = _CheckedLoadout(
            json.dumps(header, separators=(",", ":"), allow_nan=False).encode("ascii"),
            json.dumps(result, separators=(",", ":"), allow_nan=False).encode("ascii"),
        )
        if entry.size <= self.max_bytes and self.max_entries:
            with self._lock:
                if key not in self._entries:
                    while self._entries and (
                        self._bytes + entry.size > self.max_bytes or len(self._entries) >= self.max_entries
                    ):
                        self._bytes -= self._entries.popitem(last=False)[1].size
                    self._entries[key] = entry
                    self._bytes += entry.size
        return result

    def history_before_read(self, conn, context, begin, finish, window, checkpoint):
        """Reuse a complete closed history when no event crossed a selection boundary."""
        with self._lock:
            stored = self._history
        if stored is None or stored.context != context:
            return None
        if (begin, finish) == (stored.begin, stored.finish):
            return stored.restore(begin, finish, checkpoint)
        if stored.native_seconds is None:
            # Only a moving clock needs the date-format proof. Bound the covering-index
            # scan, including on an older profile with millions of observations.
            if checkpoint:
                checkpoint()
            native = conn.execute(
                "SELECT count(*) <= ? AND count(*) FILTER (WHERE typeof(timestamp) != 'text'"
                " OR length(CAST(timestamp AS BLOB)) != 20 OR timestamp NOT GLOB ?) = 0"
                " FROM (SELECT timestamp FROM main.journal_events LIMIT ?)",
                (self.max_timestamp_checks, _UTC_SECOND_PATTERN, self.max_timestamp_checks + 1),
            ).fetchone()[0]
            checked = replace(stored, native_seconds=bool(native))
            with self._lock:
                if self._history is stored:
                    self._history = checked
            stored = checked
        if not stored.native_seconds or window < timedelta():
            return None
        # These four edges bound the seed selection, history start, inclusive/exclusive
        # reward attribution and the extra second of pairing context at the upper end.
        for previous, current in (
            (stored.begin - window, begin - window),
            (stored.begin, begin),
            (stored.finish, finish),
            (stored.finish + timedelta(seconds=1), finish + timedelta(seconds=1)),
        ):
            if previous == current:
                continue
            bounds = sorted(_stamp(instant.replace(microsecond=0)) for instant in (previous, current))
            if conn.execute(
                "SELECT 1 FROM main.journal_events WHERE timestamp BETWEEN ? AND ? LIMIT 1", bounds
            ).fetchone():
                return None
        return stored.restore(begin, finish, checkpoint)

    def current_history(
        self,
        context: tuple,
        rows: list[dict],
        rules: GameRules,
        begin: datetime,
        finish: datetime,
        power: str,
        checkpoint: Callable[[], None] | None,
    ) -> dict[str, Any]:
        membership = _history_membership(rows, begin, finish, checkpoint)
        with self._lock:
            stored = self._history
        if stored is not None and stored.context == context and stored.membership == membership:
            updated = replace(stored, begin=begin, finish=finish)
            with self._lock:
                if self._history is stored:
                    self._history = updated
            return updated.restore(begin, finish, checkpoint)

        result = _derive_history(rows, rules, begin, finish, finish, power, checkpoint)
        # Open and start-clipped intervals depend on the clock between journal events.
        if membership is not None and all(
            part["end"] is not None and part["start"] != result["start"]
            for section in ("passages", "cycles")
            for part in result[section]
        ):
            try:
                # These bytes never leave this owner. Preserve references shared within the
                # result (e.g. current equipment and its entry in the profile history).
                content = marshal.dumps(result, 4, allow_code=False)
            except (ValueError, TypeError, OverflowError, RecursionError):
                return result
            if checkpoint:
                checkpoint()
            if len(content) <= self.max_history_bytes:
                with self._lock:
                    self._history = _ClosedHistory(context, membership, begin, finish, content)
        return result


_ROW_MEMBERSHIP = struct.Struct(">q????")
_UTC_SECOND_PATTERN = "dddd-dd-ddTdd:dd:ddZ".replace("d", "[0-9]")


def _pairing_window(rules: GameRules) -> timedelta:
    return timedelta(
        seconds=max(
            rules.verification.merits_pairing_seconds,
            rules.verification.bounty_pairing_seconds,
            rules.verification.bounty_fallback_seconds,
            rules.verification.handin_follow_seconds,
            rules.verification.donation_merits_lead_seconds,
            rules.verification.donation_merits_follow_seconds,
        )
    )


def _history_context(conn, rules, finish, power) -> tuple | None:
    """Identify the journal snapshot and all policies used to derive the history."""
    source = db.journal_snapshot_key(conn)
    if source is None:
        return None
    try:
        policy = json.dumps(
            [
                {f.name: getattr(part, f.name) for f in fields(part)}
                for part in (rules.combat, rules.verification, rules.power_kills)
            ],
            sort_keys=True,
            allow_nan=False,
        )
    except (ValueError, TypeError, KeyError):
        return None
    attribution = tuple(
        (key, tuple(activity.targets), tuple(activity.undermining_against))
        for key in ("commit_crimes", "scan_ships_wakes")
        if (activity := rules.activities.get(key))
    )
    return (
        *source,
        power,
        cycle_id(finish),
        tuple(sorted(rules.hostile_states)),
        attribution,
        hashlib.sha256(policy.encode("ascii")).digest(),
    )


def _history_membership(rows, begin, finish, checkpoint) -> bytes | None:
    """Identify the ordered, quota-limited selection when the window moves across events."""
    selected = hashlib.sha256()
    for row in _checked(rows, checkpoint):
        try:
            at = _moment(row["timestamp"])
            selected.update(
                _ROW_MEMBERSHIP.pack(row["event_id"], row["payload_omitted"], at < begin, at < finish, at <= finish)
            )
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, struct.error):
            return None
    return selected.digest()


def _payload(value: Any, decoder: json.JSONDecoder | None = None) -> dict[str, Any] | None:
    if isinstance(value, str):
        try:
            decoded = decoder.decode(value) if decoder is not None else json.loads(value)
        except (ValueError, TypeError, RecursionError):
            return None
        return decoded if isinstance(decoded, dict) else None
    return dict(value) if isinstance(value, Mapping) else None


def _checked[T](rows: Sequence[T], checkpoint: Callable[[], None] | None) -> Iterator[T]:
    if checkpoint is None:
        yield from rows
        return
    for index, row in enumerate(rows):
        if index % 32 == 0:
            checkpoint()
        yield row


def _normalise(
    rows: Sequence[Any], rules: GameRules, profile_until: datetime, checkpoint: Callable[[], None] | None = None
) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    result: list[dict[str, Any]] = []
    invalid = 0
    seen: set[int] = set()
    consumed = 0
    omitted: list[int] = []
    profile_cache = _active_profiles.get()
    definitions = LoadoutDefinitions(rules.combat)
    nonfinite = False

    def number(token: str) -> float:
        nonlocal nonfinite
        value = float(token)
        if not math.isfinite(value):
            nonfinite = True
        return value

    decoder = json.JSONDecoder(parse_float=number, parse_constant=number)
    # load adds one seed per family, one matching profile and one counter anchor.
    row_limit = rules.combat.max_events + len(SEED_FAMILIES) + 2
    for index, original in enumerate(_checked(rows[:row_limit], checkpoint), 1):
        try:
            row = dict(original)
        except (TypeError, ValueError):
            invalid += 1
            continue
        payload_value = row.get("payload", row)
        limit = min(rules.combat.max_payload_bytes, max(0, rules.combat.max_total_payload_bytes - consumed))
        unavailable = bool(row.get("payload_omitted"))
        payload = None
        content = None
        loadout_key = checked_loadout = None
        try:
            if isinstance(payload_value, str):
                unavailable |= len(payload_value) > limit
                if not unavailable:
                    content = payload_value.encode("utf-8")
                    size = len(content)
                    unavailable = size > limit
                    if not unavailable:
                        payload = payload_value
                        consumed += size
            elif isinstance(payload_value, Mapping) and not unavailable:
                chunks, size = [], 0
                for chunk in json.JSONEncoder(allow_nan=False).iterencode(payload_value):
                    if len(chunk) > limit - size:
                        unavailable = True
                        break
                    size += len(chunk.encode("utf-8"))
                    if size > limit:
                        unavailable = True
                        break
                    chunks.append(chunk)
                if not unavailable:
                    payload = "".join(chunks)
                    consumed += size
        except (ValueError, TypeError, RecursionError, OverflowError):
            payload = None
        if payload is not None and profile_cache is not None and row.get("event") == "Loadout":
            # Only admitted bytes can reuse a previous parse. Mapping inputs are serialized with ASCII escapes.
            source = content if content is not None else payload.encode("ascii")
            loadout_key, checked_loadout = profile_cache.lookup(row, source, rules.combat)
        nonfinite = False
        if checked_loadout is not None:
            ev = json.loads(checked_loadout.header)
        elif unavailable:
            ev, payload = {}, "{}"
        else:
            ev = _payload(payload, decoder)
        try:
            moment = _moment(str(row.get("timestamp") or (ev or {}).get("timestamp") or ""))
        except (ValueError, TypeError, OverflowError):
            moment = None
        identity = _integer(row.get("event_id", index))
        event = str(row.get("event") or (ev or {}).get("event") or "")
        if ev is None or moment is None or identity is None or identity in seen or event not in EVENTS:
            invalid += 1
            continue
        seen.add(identity)
        if nonfinite:
            # A later duplicate JSON key can overwrite the offending number. Check the decoded object.
            try:
                payload = json.dumps(ev, allow_nan=False)
            except (ValueError, TypeError, RecursionError, OverflowError):
                invalid += 1
                continue
        if unavailable:
            omitted.append(identity)
        entry = {
            **row,
            "event_id": identity,
            "event": event,
            "timestamp": _stamp(moment),
            "payload": payload,
            "ev": ev,
            "moment": moment,
            "payload_unavailable": unavailable,
        }
        if event == "Loadout":
            entry.update(loadout_key=loadout_key, checked_loadout=checked_loadout)
            if checked_loadout is None and moment <= profile_until:
                entry["weapon_profile"] = profile_from_loadout(
                    ev, rules.combat, source_event_id=identity, at=entry["timestamp"], definitions=definitions
                )
            # Keep the header for context. The chronological pass admits the detached profile to the cache.
            ev.pop("Modules", None)
        result.append(entry)
    result.sort(key=lambda row: (row["moment"], row["event_id"]))
    return (
        result,
        invalid,
        {
            "payload_bytes": consumed,
            "payload_budget_exceeded": bool(omitted),
            "payload_omitted_event_ids": omitted,
            "payload_omitted_events": [
                {"event_id": row["event_id"], "event": row["event"], "at": row["timestamp"]}
                for row in result
                if row["payload_unavailable"]
            ],
            "max_payload_bytes": rules.combat.max_payload_bytes,
            "max_total_payload_bytes": rules.combat.max_total_payload_bytes,
            "input_row_count": len(rows),
            "processed_row_limit": row_limit,
            "row_limit_reached": len(rows) > row_limit,
        },
    )


def _merits() -> dict[str, Any]:
    return {
        "raw": 0,
        "reconciled": 0,
        "excluded": 0,
        "assignment_probable": 0,
        "ambiguous": 0,
        "combat_candidate": 0,
        "crime_candidate": 0,
        "unattributed": 0,
        "observed_gain_count": 0,
        "unreconciled_gain_count": 0,
        "exclusive_combat": None,
        "has_observed_payment": False,
    }


def _counts() -> dict[str, int]:
    return {event: 0 for event in sorted(REWARDS)}


def _rate(amount: int | float, seconds: float | None) -> float | None:
    if seconds is None or seconds <= 0:
        return None
    try:
        return _number(amount / seconds * 3600)
    except (OverflowError, ValueError):
        return None


def _rates(counts: Mapping[str, int], merits: Mapping[str, Any], seconds: float | None) -> dict[str, Any]:
    paid = merits["has_observed_payment"] and not merits["unreconciled_gain_count"]
    return {
        "reward_events_per_hour": _rate(sum(counts.values()), seconds),
        "passage_merits_per_hour": (
            _rate(merits["reconciled"] - merits["excluded"] - merits["assignment_probable"], seconds) if paid else None
        ),
        "combat_candidate_merits_per_hour": _rate(merits["combat_candidate"], seconds) if paid else None,
    }


def _context(power: str) -> dict[str, Any]:
    return {
        "ship": None,
        "ship_id": None,
        "social_mode": None,
        "mode": None,
        "team_state": "unknown",
        "crew_state": "unknown",
        "fighter_state": "unknown",
        "player_role": None,
        "system_address": None,
        "star_system": None,
        "zone_type": None,
        "zone_localised": None,
        "power": canonical_power(power),
        "power_source": "request",
        "powers": [],
        "state": None,
        "camp": None,
        "at": None,
        "zone_at": None,
        "cycle": None,
        "equipment_state": "unknown",
        "synthesis_event_ids": [],
    }


def _passage(row: dict[str, Any], kind: str, ctx: dict[str, Any], profile: Any, start: datetime) -> dict[str, Any]:
    moment = row["moment"]
    in_operation = kind == "operation"
    partial = moment < start or kind == "unclassified"
    return {
        "id": row["event_id"],
        "start_event_id": row["event_id"],
        "end_event_id": None,
        "kind": kind,
        "start": _stamp(max(start, moment)),
        "end": None,
        "observed_until": _stamp(max(start, moment)),
        "closed": False,
        "partial": partial,
        "end_reason": None,
        "reasons": ["start_not_observed"] if partial else [],
        "duration_seconds": None,
        "observed_duration_seconds": 0.0,
        "system_address": None if in_operation else ctx["system_address"],
        "star_system": None if in_operation else ctx["star_system"],
        "zone_type": None if in_operation else ctx["zone_type"],
        "zone_localised": None if in_operation else ctx["zone_localised"],
        "power": ctx["power"],
        "power_source": ctx["power_source"],
        "powers": [] if in_operation else list(ctx["powers"]),
        "state": None if in_operation else ctx["state"],
        "cycle": cycle_id(moment),
        "camp": None,
        "awarding_factions": [],
        "victim_factions": [],
        "profile_event_ids": [profile["source_event_id"]] if profile else [],
        "build_signatures": [profile["signature"]] if profile and ctx["equipment_state"] == "received" else [None],
        "equipment_state": ctx["equipment_state"],
        "synthesis_event_ids": list(ctx["synthesis_event_ids"]),
        "context_changes": [],
        "social_mode": ctx["social_mode"],
        "player_role": ctx["player_role"],
        "team_state": ctx["team_state"],
        "crew_state": ctx["crew_state"],
        "fighter_state": ctx["fighter_state"],
        "counts": _counts(),
        "credits": 0.0,
        "credit_known_count": 0,
        "shared_reward_count": 0,
        "sharing_unknown_count": 0,
        "target_classes": {},
        "merits": _merits(),
        "rates": {},
    }


def _close(passage: dict[str, Any], row: dict[str, Any], reason: str, *, interrupted: bool = False) -> None:
    passage.update(end=row["timestamp"], end_event_id=row["event_id"], end_reason=reason, closed=True)
    passage["partial"] |= interrupted
    if interrupted and reason not in passage["reasons"]:
        passage["reasons"].append(reason)


def _track(passage: dict[str, Any], ctx: dict[str, Any], profile: Any) -> None:
    fields = ("power", "cycle") if passage["kind"] == "operation" else ("power", "cycle", "state", "powers")
    for field in fields:
        if passage[field] != ctx[field] and field not in passage["context_changes"]:
            passage["context_changes"].append(field)
    for key in ("team_state", "crew_state", "fighter_state"):
        if passage[key] != ctx[key]:
            passage[key] = "mixed"
    if passage["player_role"] != ctx["player_role"]:
        passage["player_role"] = "mixed"
    if passage["equipment_state"] != ctx["equipment_state"]:
        passage["equipment_state"] = "mixed"
    for identity in ctx["synthesis_event_ids"]:
        if identity not in passage["synthesis_event_ids"]:
            passage["synthesis_event_ids"].append(identity)
    if not profile or ctx["equipment_state"] != "received":
        if None not in passage["build_signatures"]:
            passage["build_signatures"].append(None)
        reason = (
            "synthesis_effect_not_modelled"
            if ctx["equipment_state"] == "synthesis_unknown"
            else "equipment_not_confirmed"
        )
        if reason not in passage["reasons"]:
            passage["reasons"].append(reason)
    if profile:
        for key, value in (
            ("profile_event_ids", profile["source_event_id"]),
            ("build_signatures", profile["signature"] if ctx["equipment_state"] == "received" else None),
        ):
            if value not in passage[key]:
                passage[key].append(value)


def _track_effort(
    trip: dict[str, Any], row: Mapping[str, Any], ctx: Mapping[str, Any], profile: Any, source: Any
) -> None:
    """Keep whole-trip evidence in the existing chronology, including time outside a zone."""
    evidence = trip["effort_evidence"]
    for field, value in (
        ("commander_scopes", row.get("commander_scope")),
        ("ship_ids", ctx.get("ship_id")),
        ("modes", ctx.get("mode")),
        ("equipment_states", ctx.get("equipment_state")),
        ("signatures", profile.get("signature") if profile else None),
        ("profile_event_ids", source.get("event_id") if source else None),
    ):
        if value not in evidence[field]:
            evidence[field].append(value)
    if source and not any(item["event_id"] == source["event_id"] for item in evidence["profiles"]):
        evidence["profiles"].append(
            {field: source.get(field) for field in ("event_id", "timestamp", "commander_scope", "fleet_ship_id")}
        )
    if row.get("payload_unavailable"):
        evidence["reason_codes"].append("effort_payload_unknown")
    if evidence["last_at"] == row["timestamp"]:
        evidence["reason_codes"].append("effort_simultaneous_order_unknown")
    evidence["last_at"] = row["timestamp"]
    if row["event"] in {"Undocked", "Docked", "Loadout", "ShipyardSwap", "ShipyardNew", "GameModeChange", "Synthesis"}:
        evidence["events"].append(
            {
                "event_id": row["event_id"],
                "event": row["event"],
                "at": row["timestamp"],
                "commander_scope": row.get("commander_scope"),
                "ship_id": ctx.get("ship_id"),
                "profile_event_id": source.get("event_id") if source else None,
            }
        )


def _reward(row: dict[str, Any], passage: dict[str, Any] | None) -> dict[str, Any]:
    ev, event = row["ev"], row["event"]
    amount = _number(ev.get("TotalReward")) if event == "Bounty" else _number(ev.get("Reward"))
    overflow = False
    if amount is None and event == "Bounty" and isinstance(ev.get("Rewards"), list):
        parts = [_number(value.get("Reward")) for value in ev["Rewards"] if isinstance(value, Mapping)]
        if parts and len(parts) == len(ev["Rewards"]) and all(value is not None for value in parts):
            amount = _number(sum(value for value in parts if value is not None))
            overflow = amount is None
    sharing = _integer(ev.get("SharedWithOthers")) if event == "Bounty" else None
    target = ev.get("Target") if isinstance(ev.get("Target"), str) else None
    if passage is not None:
        passage["counts"][event] += 1
        if amount is not None:
            if passage["credits"] is not None:
                passage["credits"] = _number(passage["credits"] + amount)
                if passage["credits"] is None:
                    passage["reasons"].append("credit_total_not_representable")
            passage["credit_known_count"] += 1
        elif overflow:
            passage["credits"] = None
            if "credit_total_not_representable" not in passage["reasons"]:
                passage["reasons"].append("credit_total_not_representable")
        if event == "Bounty":
            passage["shared_reward_count" if sharing is not None else "sharing_unknown_count"] += 1
            if target:
                passage["target_classes"][target] = passage["target_classes"].get(target, 0) + 1
        for native, field in (("AwardingFaction", "awarding_factions"), ("VictimFaction", "victim_factions")):
            value = ev.get(native)
            if isinstance(value, str) and value and value not in passage[field]:
                passage[field].append(value)
    return {
        "event_id": row["event_id"],
        "event": event,
        "at": row["timestamp"],
        "passage_id": passage["id"] if passage else None,
        "raw_merits": None,
        "reconciled_merits": None,
        "classification": "reward",
        "candidate_event_ids": [],
        "competing_event_ids": [],
        "reason": "native_reward_not_representable" if overflow else "native_participation_reward",
        "power": None,
        "credits": amount,
        "shared_with_others": sharing,
        "target": target,
        "awarding_faction": ev.get("AwardingFaction"),
        "victim_faction": ev.get("VictimFaction"),
        "payload_unavailable": row["payload_unavailable"],
    }


def _window(rules: GameRules, row: dict[str, Any], gained: dict[str, Any]) -> bool:
    ev, event = row["ev"], row["event"]
    seconds = (gained["moment"] - row["moment"]).total_seconds()
    verification = rules.verification
    if event in REWARDS:
        return 0 <= seconds <= verification.bounty_pairing_seconds
    if event == "CommitCrime":
        return 0 <= seconds <= verification.bounty_fallback_seconds
    if event == "MissionCompleted" and _number(ev.get("Donated")):
        return -verification.donation_merits_lead_seconds <= seconds <= verification.donation_merits_follow_seconds
    if event in ("MarketSell", "MissionCompleted"):
        return 0 <= seconds <= verification.merits_pairing_seconds
    if event in ("SellExplorationData", "MultiSellExplorationData", "SellOrganicData"):
        return abs(seconds) <= verification.merits_pairing_seconds
    return 0 <= seconds <= verification.handin_follow_seconds


def _reconciled(rows: list[dict[str, Any]], rules: GameRules) -> tuple[dict[int, int], set[int]]:
    result: dict[int, int] = {}
    block: list[dict[str, Any]] = []
    power: str | None = None
    unavailable: set[int] = set()

    def close_block() -> None:
        if len(block) > rules.combat.max_counter_block_events:
            unavailable.update(row["event_id"] for row in block if row["event"] == "PowerplayMerits")
        else:
            result.update(real_merits(block))

    for row in rows:
        event, ev = row["event"], row["ev"]
        named = canonical_power(ev.get("Power")) if isinstance(ev.get("Power"), str) else None
        reset = event in ("PowerplayJoin", "PowerplayLeave", "PowerplayDefect") or (
            named is not None and power is not None and named != power
        )
        if reset:
            close_block()
            block = []
        if named is not None:
            power = named
        if event == "Powerplay" and _integer(ev.get("Merits")) is not None:
            block.append(row)
            close_block()
            block = [row]
        elif event == "PowerplayMerits" and _integer(ev.get("MeritsGained")) is not None:
            if _integer(ev.get("TotalMerits")) is None:
                valid_ev = dict(ev)
                valid_ev.pop("TotalMerits", None)
                block.append({**row, "payload": json.dumps(valid_ev)})
            else:
                block.append(row)
    close_block()
    return result, unavailable


def _counter_checks(rows: list[dict[str, Any]], real: dict[int, int]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    anchor: dict[str, Any] | None = None
    subtotal = 0
    gain_ids: list[int] = []
    invalid = False
    for row in rows:
        if row["event"] in ("PowerplayJoin", "PowerplayLeave", "PowerplayDefect"):
            anchor, subtotal = None, 0
            gain_ids, invalid = [], False
        if row["event"] == "PowerplayMerits":
            subtotal += real.get(row["event_id"], 0)
            gain_ids.append(row["event_id"])
            gained = _integer(row["ev"].get("MeritsGained"))
            total = _integer(row["ev"].get("TotalMerits"))
            named = row["ev"].get("Power")
            invalid |= (
                row["event_id"] not in real
                or gained is None
                or total is None
                or (gained is not None and total is not None and total < gained)
            )
            if isinstance(named, str) and anchor is not None:
                invalid |= canonical_power(named) != anchor["power"]
        if row["event"] != "Powerplay":
            continue
        total = _integer(row["ev"].get("Merits"))
        named = canonical_power(row["ev"].get("Power"))
        if anchor is not None and total is not None and named == anchor["power"]:
            delta = total - anchor["total"]
            checks.append(
                {
                    "start": anchor["at"],
                    "end": row["timestamp"],
                    "power": named,
                    "snapshot_delta": delta,
                    "reconciled_sum": subtotal,
                    "residual": delta - subtotal,
                    "gain_event_ids": list(gain_ids),
                    "valid": not invalid and delta >= 0 and delta == subtotal,
                }
            )
        anchor = {"at": row["timestamp"], "total": total, "power": named} if total is not None else None
        subtotal = 0
        gain_ids, invalid = [], False
    return checks


def _counter_coverage(
    rows: list[dict[str, Any]], checks: list[dict[str, Any]], start: datetime, end: datetime
) -> dict[str, Any]:
    """Qualify received counters without filling gaps or reallocating rewards."""
    gains = [row for row in rows if row["event"] == "PowerplayMerits" and start <= row["moment"] < end]
    relevant_ids = {row["event_id"] for row in gains}
    relevant_checks = [check for check in checks if relevant_ids.intersection(check["gain_event_ids"])]
    covered = {identity for check in relevant_checks if check["valid"] for identity in check["gain_event_ids"]}
    invalid = 0
    for row in rows:
        ev, event = row["ev"], row["event"]
        if event == "Powerplay":
            invalid += int(_integer(ev.get("Merits")) is None)
        elif event == "PowerplayMerits":
            gained, total = _integer(ev.get("MeritsGained")), _integer(ev.get("TotalMerits"))
            invalid += int(
                gained is None or total is None or (gained is not None and total is not None and total < gained)
            )
    return {
        "counter_reconciliation_complete": bool(gains) and not invalid and relevant_ids <= covered,
        "counter_invalid_count": invalid,
    }


def _sum_merits(target: dict[str, Any], values: dict[str, Any]) -> None:
    for key in target:
        if key == "exclusive_combat":
            continue
        if key == "has_observed_payment":
            target[key] |= values[key]
        else:
            target[key] += values[key]


def _add_gain(merits: dict[str, Any], entry: dict[str, Any]) -> None:
    if entry["raw_merits"] is None:
        merits["unreconciled_gain_count"] += 1
        return
    merits["raw"] += entry["raw_merits"]
    if entry["reconciled_merits"] is None:
        merits["unreconciled_gain_count"] += 1
        return
    merits["reconciled"] += entry["reconciled_merits"]
    merits["observed_gain_count"] += 1
    merits["has_observed_payment"] = True
    classification = entry["classification"]
    key = "excluded" if classification == "noncombat_candidate" else classification
    if key in merits and key != "reconciled_zero":
        merits[key] += entry["reconciled_merits"]


def _groups(passages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fields = (
        "kind",
        "system_address",
        "zone_type",
        "power",
        "powers",
        "state",
        "cycle",
        "camp",
        "build_signatures",
        "equipment_state",
        "context_changes",
        "social_mode",
        "team_state",
        "crew_state",
        "fighter_state",
        "player_role",
    )
    grouped: dict[str, dict[str, Any]] = {}
    for passage in passages:
        key = json.dumps([passage[field] for field in fields], sort_keys=True)
        if key not in grouped:
            grouped[key] = {field: passage[field] for field in fields} | {
                "passage_ids": [],
                "complete_count": 0,
                "partial_count": 0,
                "zero_reward_count": 0,
                "awarding_factions": [],
                "victim_factions": [],
                "duration_seconds": 0.0,
                "payment_unknown_count": 0,
                "counts": _counts(),
                "merits": _merits(),
                "rates": {},
                "first_at": passage["start"],
                "last_at": passage["observed_until"],
                "qualification": "partial_only",
            }
        group = grouped[key]
        group["passage_ids"].append(passage["id"])
        group["last_at"] = passage["observed_until"]
        for field in ("awarding_factions", "victim_factions"):
            for faction in passage[field]:
                if faction not in group[field]:
                    group[field].append(faction)
        if passage["duration_seconds"] is None:
            group["partial_count"] += 1
            continue
        group["complete_count"] += 1
        group["duration_seconds"] += passage["duration_seconds"]
        group["zero_reward_count"] += int(not sum(passage["counts"].values()))
        group["payment_unknown_count"] += int(not passage["merits"]["has_observed_payment"])
        group["qualification"] = "observed_passage"
        for kind, count in passage["counts"].items():
            group["counts"][kind] += count
        _sum_merits(group["merits"], passage["merits"])
    for group in grouped.values():
        group["rates"] = _rates(group["counts"], group["merits"], group["duration_seconds"])
    return list(grouped.values())


def proposal(data: Mapping[str, Any], *, kind: str, context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return a qualified local activity independently of any observed rate."""
    ctx = dict(context or data["context"])
    profile = data["profiles"]["current"]
    reasons: list[str] = []
    if kind == "operation":
        eligibility = "applicable" if ctx.get("mode") == "Operation" else "unknown"
        if eligibility == "unknown":
            reasons.append("operation_access_unknown")
    else:
        eligibility = "conditional" if ctx.get("zone_type") else "unknown"
        if not ctx.get("zone_type"):
            reasons.append("current_typed_zone_unknown")
        if not ctx.get("camp"):
            reasons.append("chosen_camp_unknown")
        if not ctx.get("power") or not ctx.get("powers"):
            reasons.append("power_context_unknown")
        elif ctx["power"] not in ctx["powers"]:
            eligibility = "unavailable"
            reasons.append("player_power_not_in_observed_powers")
        if ctx.get("zone_type"):
            reasons.append("observed_zone_not_current_availability_proof")
        if (
            ctx.get("zone_current") is True
            and ctx.get("camp")
            and ctx.get("power")
            and ctx.get("power") in (ctx.get("powers") or [])
        ):
            eligibility = "applicable"
            reasons = [reason for reason in reasons if reason != "observed_zone_not_current_availability_proof"]
    matches = []
    required_context = ("social_mode", "team_state", "crew_state", "fighter_state", "player_role")
    comparison_unknown = any(ctx.get(field) in (None, "", "unknown", "mixed") for field in required_context)
    if kind != "operation":
        comparison_unknown |= not ctx.get("camp") or not ctx.get("state") or not ctx.get("powers")
    if not ctx.get("cycle") or not ctx.get("power"):
        comparison_unknown = True
    for index, group in enumerate(data["groups"]):
        if comparison_unknown or group["context_changes"]:
            continue
        if group["kind"] != kind or not group["complete_count"] or not profile or not profile["signature"]:
            continue
        if group["build_signatures"] != [profile["signature"]]:
            continue
        if any(
            group[field] != ctx.get(field)
            for field in (
                "power",
                "cycle",
                "camp",
                "social_mode",
                "team_state",
                "crew_state",
                "fighter_state",
                "player_role",
            )
        ):
            continue
        if group["equipment_state"] != "received" or ctx.get("equipment_state") != "received":
            continue
        if kind != "operation" and any(
            group[field] != ctx.get(field) for field in ("system_address", "zone_type", "state")
        ):
            continue
        if kind != "operation" and sorted(group["powers"]) != sorted(ctx.get("powers") or []):
            continue
        matches.append(index)
    seconds = sum(data["groups"][index]["duration_seconds"] for index in matches)
    paid = any(data["groups"][index]["merits"]["has_observed_payment"] for index in matches)
    merits = sum(
        data["groups"][index]["merits"]["reconciled"]
        - data["groups"][index]["merits"]["excluded"]
        - data["groups"][index]["merits"]["assignment_probable"]
        for index in matches
    )
    rate = _rate(merits, seconds) if paid else None
    if not matches:
        reasons.append("comparable_passages_unknown")
    if comparison_unknown:
        reasons.append("comparison_context_unknown")
    if any(data["groups"][index]["merits"]["ambiguous"] for index in matches):
        reasons.append("competing_payment_sources")
    if any(data["groups"][index]["payment_unknown_count"] for index in matches):
        reasons.append("some_payments_not_observed")
    if profile is None:
        reasons.append("current_equipment_unknown")
        if eligibility == "applicable":
            eligibility = "conditional"
    elif not profile["signature"]:
        reasons.append("equipment_comparison_unknown")
    no_weapons = bool(
        profile
        and profile["coverage_complete"]
        and profile["weapon_count"] == 0
        and not profile["unknown_module_slots"]
    )
    if no_weapons:
        eligibility = "unavailable"
        reasons.append("no_offensive_weapons")
    if ctx.get("equipment_state") == "synthesis_unknown":
        reasons.append("synthesis_effect_not_modelled")
        if eligibility == "applicable":
            eligibility = "conditional"
    coverage = data["coverage"]
    blocked = []
    if coverage.get("truncated"):
        blocked.append("event_limit_reached")
    if coverage.get("invalid_event_count"):
        blocked.append("invalid_events_observed")
    if not coverage.get("counter_reconciliation_complete"):
        blocked.append("counter_reconciliation_incomplete")
    if coverage.get("counter_invalid_count"):
        blocked.append("counter_notifications_invalid")
    if coverage.get("retention_complete") is False:
        blocked.append("retention_replay_not_confirmed")
    if coverage.get("association_truncated"):
        blocked.append("association_limit_reached")
    if coverage.get("payload_budget_exceeded"):
        blocked.append("payload_budget_exceeded")
    if coverage.get("counter_truncated"):
        blocked.append("counter_block_limit_reached")
    if coverage.get("assignment_context_truncated"):
        blocked.append("assignment_context_incomplete")
    reasons.extend(reason for reason in blocked if reason not in reasons)
    if blocked or no_weapons or eligibility == "unavailable":
        rate = None
    return {
        "kind": kind,
        "activity_key": "combat_operations" if kind == "operation" else "powerplay_cz",
        "eligibility": eligibility,
        "reasons": reasons,
        "system_address": None if kind == "operation" else ctx.get("system_address"),
        "zone_type": None if kind == "operation" else ctx.get("zone_type"),
        "power": ctx.get("power"),
        "camp": ctx.get("camp"),
        "profile": profile,
        "group_indexes": matches,
        "rate": rate,
        "rate_kind": "observed_passage" if rate is not None else None,
    }


def derive(
    rows: Sequence[Any],
    rules: GameRules,
    *,
    start: datetime | str,
    end: datetime | str,
    now: datetime | str,
    power: str,
    system_address: int | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Reduce received events without I/O, a real clock, or damage/merit formulas."""
    begin, finish, computed = _moment(start), _moment(end), _moment(now)
    finish = min(finish, computed)
    if finish < begin:
        raise ValueError("combat end precedes start")
    result = _derive_history(rows, rules, begin, finish, computed, power, checkpoint)
    _select_system(result, system_address, checkpoint)
    result["proposals"] = [proposal(result, kind=kind) for kind in ("powerplay_cz", "operation")]
    return result


def _derive_history(
    rows: Sequence[Any],
    rules: GameRules,
    begin: datetime,
    finish: datetime,
    computed: datetime,
    power: str,
    checkpoint: Callable[[], None] | None,
) -> dict[str, Any]:
    events, invalid, payload_coverage = _normalise(rows, rules, min(computed, finish), checkpoint)
    events = [row for row in events if row["moment"] <= computed]
    real, counter_unavailable = _reconciled(events, rules)
    ctx = _context(power)
    controller = None
    profiles: list[dict[str, Any]] = []
    profile_cache = _active_profiles.get()
    current: dict[str, Any] | None = None
    effort_profile_source: dict[str, Any] | None = None
    passages: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None
    cycles: list[dict[str, Any]] = []
    cycle: dict[str, Any] | None = None
    ledger: list[dict[str, Any]] = []
    passage_for: dict[int, dict[str, Any]] = {}
    location_for: dict[int, int | None] = {}
    watch = AssignmentWatch(rules)
    weekly: set[int] = set()
    sources: list[dict[str, Any]] = []
    last_load: dict[str, Any] | None = None
    reconnect_passage: dict[str, Any] | None = None
    assignment_truncated = False
    for row in _checked(events, checkpoint):
        moment, ev, event = row["moment"], row["ev"], row["event"]
        source = event in REWARDS | NONCOMBAT_SOURCES or (event == "CommitCrime" and is_murder(ev))
        if source:
            sources.append(row)
        if not assignment_truncated and len(watch.sources) + len(watch.run) >= rules.combat.max_counter_block_events:
            assignment_truncated = True
            weekly.clear()
        if source and not assignment_truncated:
            try:
                watch.saw(event, ev, moment)
            except (TypeError, ValueError, OverflowError):
                assignment_truncated = True
                weekly.clear()
        if event == "PowerplayMerits" and not assignment_truncated:
            if watch.is_assignment(real.get(row["event_id"], 0), moment, token=row["event_id"]):
                weekly.add(row["event_id"])
        for _, _, token in watch.reclaim():
            weekly.discard(token)
        if moment > finish:
            continue
        ctx["at"] = row["timestamp"]
        ctx["cycle"] = cycle_id(moment)
        if active:
            active["observed_until"] = row["timestamp"]
        if event in ("LoadGame", "Shutdown", "Died"):
            controller = None
            if active:
                _close(active, row, "reconnection" if event == "LoadGame" else event.lower(), interrupted=True)
                reconnect_passage = active if event == "LoadGame" and active["kind"] == "operation" else None
                active = None
            if cycle:
                cycle["end"] = row["timestamp"]
                cycle["end_event_id"] = row["event_id"]
                cycle["reasons"].append("continuity_interrupted")
                cycle = None
            ctx.update(
                team_state="unknown",
                crew_state="unknown",
                fighter_state="unknown",
                player_role=None,
                zone_type=None,
                zone_localised=None,
                zone_at=None,
                mode=None,
            )
            if event == "LoadGame":
                ctx["social_mode"] = ev.get("GameMode")
                last_load = row
        if event in ("LoadGame", "Loadout", "ShipyardSwap", "ShipyardNew"):
            ship = ev.get("Ship") or ev.get("ShipType")
            identity = _integer(ev.get("ShipID"))
            ctx["ship"], ctx["ship_id"] = ship.lower() if isinstance(ship, str) and ship else None, identity
            current = None
            effort_profile_source = None
            ctx["equipment_state"] = "unknown"
            ctx["synthesis_event_ids"] = []
            if event == "Loadout":
                profile = (
                    profile_cache.read(row, rules.combat, prepared=row.get("weapon_profile"))
                    if profile_cache is not None
                    else row["weapon_profile"]
                )
                profiles.append(profile)
                if identity is not None and ctx["ship"]:
                    current = profile
                    effort_profile_source = row
                    ctx["equipment_state"] = "received"
        if event == "Synthesis":
            # The journal does not supply an applied damage calculation for a recipe.
            ctx["equipment_state"] = "synthesis_unknown"
            ctx["synthesis_event_ids"].append(row["event_id"])
        if event in ("Location", "FSDJump", "CarrierJump"):
            owner = ev.get("ControllingPower")
            controller = canonical_power(owner) if isinstance(owner, str) else None
            address = _integer(ev.get("SystemAddress")) or _integer(row.get("system_address"))
            if active and active["kind"] != "operation" and address != ctx["system_address"]:
                _close(active, row, "system_changed")
                active = None
            ctx.update(
                system_address=address,
                star_system=ev.get("StarSystem") or row.get("star_system"),
                powers=sorted(present_powers(ev) or []),
                state=ev.get("PowerplayState"),
            )
            if event != "Location":
                ctx.update(zone_type=None, zone_localised=None, zone_at=None)
        if event in ("Powerplay", "PowerplayJoin", "PowerplayDefect") and isinstance(ev.get("Power"), str):
            named = canonical_power(ev["Power"])
            if ctx["power"] != named and active:
                _close(active, row, "power_changed", interrupted=True)
                active = None
            ctx["power"], ctx["power_source"] = named, "journal"
        if event == "PowerplayLeave":
            if active:
                _close(active, row, "power_left", interrupted=True)
                active = None
            ctx["power"], ctx["power_source"] = None, "journal"
        if event == "GameModeChange":
            mode = ev.get("GameMode")
            if mode == "MainGame" and reconnect_passage and last_load:
                adjacent = (
                    row.get("file_id") is not None
                    and row.get("file_id") == last_load.get("file_id")
                    and row.get("line_no") == (last_load.get("line_no") or -2) + 1
                    and timedelta(0) <= moment - last_load["moment"] <= timedelta(seconds=1)
                )
                if adjacent:
                    reconnect_passage.update(
                        partial="start_not_observed" in reconnect_passage["reasons"], end_reason="main_game_after_load"
                    )
                    reconnect_passage["reasons"].remove("reconnection")
                    reconnect_passage["end_event_id"] = row["event_id"]
                reconnect_passage = None
            if active:
                _close(active, row, "mode_changed")
                active = None
            ctx["mode"] = mode
            ctx.update(zone_type=None, zone_localised=None, zone_at=None)
            if mode == "Operation":
                active = _passage(row, "operation", ctx, current, begin)
                passages.append(active)
        if event in ("SupercruiseEntry", "Docked"):
            if active and active["kind"] != "operation":
                _close(active, row, "supercruise" if event == "SupercruiseEntry" else "docked")
                active = None
            ctx.update(zone_type=None, zone_localised=None, zone_at=None)
        if event == "SupercruiseDestinationDrop" and ctx["mode"] != "Operation":
            if active:
                _close(active, row, "new_drop")
                active = None
            zone = ev.get("Type")
            typed = isinstance(zone, str) and any(zone.startswith(prefix) for prefix in rules.combat.cz_type_prefixes)
            ctx.update(
                zone_type=zone if typed else None,
                zone_localised=ev.get("Type_Localised") if typed else None,
                zone_at=row["timestamp"] if typed else None,
            )
            # Keep the Powerplay proposal context separate from BGS and navigation sites.
            site = "powerplay_cz" if typed else local_combat_site(zone)
            if site:
                active = _passage(row, site, ctx, current, begin)
                active.update(zone_type=zone, zone_localised=ev.get("Type_Localised"))
                passages.append(active)
        if event == "CommitCrime" and source:
            effect = (
                activity_for(controller, ctx["state"], ctx["power"], rules.hostile_states, frozenset(ctx["powers"]))
                if ctx["mode"] != "Operation" and ctx["power"] and isinstance(ctx["state"], str)
                else None
            )
            crime = rules.activities.get("commit_crimes")
            scan = rules.activities.get("scan_ships_wakes")
            row["crime_eligible"] = bool(effect and crime and crime.pays(effect, controller))
            row["scan_ineligible"] = bool(
                effect and scan and scan.target_rule_field(effect, controller) and not scan.pays(effect, controller)
            )
        if event == "WingLeave":
            ctx["team_state"] = "absent"
        elif event in ("WingJoin", "WingAdd"):
            ctx["team_state"] = "present"
        if event in ("JoinACrew", "CrewMemberJoins", "CrewLaunchFighter", "CrewMemberRoleChange"):
            ctx["crew_state"] = "present"
        elif event in ("QuitACrew", "EndCrewSession"):
            ctx["crew_state"] = "absent"
            ctx["player_role"] = None
        elif event in ("CrewMemberQuits", "KickCrewMember"):
            ctx["crew_state"] = "unknown"
        if event == "ChangeCrewRole":
            ctx["player_role"] = ev.get("Role")
            ctx["crew_state"] = "present"
        if event in ("LaunchFighter", "CrewLaunchFighter"):
            ctx["fighter_state"] = "present"
        elif event in ("DockFighter", "FighterDestroyed"):
            ctx["fighter_state"] = "unknown"  # another fighter may still be deployed
        if event == "VehicleSwitch":
            ctx["player_role"] = ev.get("To")
        if active:
            _track(active, ctx, current)
            passage_for[row["event_id"]] = active
        location_for[row["event_id"]] = None if ctx["mode"] == "Operation" else ctx["system_address"]
        if cycle:
            _track_effort(cycle, row, ctx, current, effort_profile_source)
        if event == "Undocked":
            if cycle:
                cycle["reasons"].append("departure_repeated")
                cycle["end"], cycle["end_event_id"] = row["timestamp"], row["event_id"]
            cycle = {
                "id": row["event_id"],
                "start": _stamp(max(begin, moment)),
                "end": None,
                "start_event_id": row["event_id"],
                "end_event_id": None,
                "closed": False,
                "partial": moment < begin,
                "duration_seconds": None,
                "passage_ids": [],
                "merits": _merits(),
                "counts": _counts(),
                "rates": {},
                "reasons": [],
                "effort_evidence": {
                    "commander_scopes": [],
                    "ship_ids": [],
                    "modes": [],
                    "equipment_states": [],
                    "signatures": [],
                    "profile_event_ids": [],
                    "profiles": [],
                    "events": [],
                    "reason_codes": [],
                    "last_at": None,
                },
            }
            _track_effort(cycle, row, ctx, current, effort_profile_source)
            cycles.append(cycle)
        elif event == "Docked" and cycle:
            cycle.update(end=row["timestamp"], end_event_id=row["event_id"], closed=True)
            if not cycle["partial"]:
                cycle["duration_seconds"] = (moment - _moment(cycle["start"])).total_seconds()
            cycle = None
        if not begin <= moment < finish:
            continue
        if cycle and active and active["id"] not in cycle["passage_ids"]:
            cycle["passage_ids"].append(active["id"])
        if event in REWARDS:
            if active is None:
                active = _passage(row, "unclassified", ctx, current, begin)
                passages.append(active)
                passage_for[row["event_id"]] = active
            reward = _reward(row, active)
            reward["system_address"] = location_for[row["event_id"]]
            ledger.append(reward)
            if cycle and active["id"] not in cycle["passage_ids"]:
                cycle["passage_ids"].append(active["id"])
        elif event in ("RedeemVoucher", "PowerplayVoucher"):
            ledger.append(
                {
                    "event_id": row["event_id"],
                    "event": event,
                    "at": row["timestamp"],
                    "passage_id": active["id"] if active else None,
                    "raw_merits": None,
                    "reconciled_merits": None,
                    "classification": "voucher",
                    "candidate_event_ids": [],
                    "competing_event_ids": [],
                    "reason": "redemption_not_new_reward",
                    "power": ev.get("Power"),
                    "credits": _number(ev.get("Amount")),
                    "system_address": location_for[row["event_id"]],
                    "payload_unavailable": row["payload_unavailable"],
                }
            )
    for passage in passages:
        if not passage["closed"]:
            passage["partial"] = True
            passage["reasons"].append("end_not_observed")
        until = _moment(passage["end"]) if passage["end"] else finish
        passage["observed_until"] = _stamp(until)
        seconds = max(0.0, (until - _moment(passage["start"])).total_seconds())
        passage["observed_duration_seconds"] = seconds
        if passage["closed"] and not passage["partial"]:
            passage["duration_seconds"] = seconds
    source_moments = [source["moment"] for source in sources]
    window = _pairing_window(rules)
    association_links = 0
    association_truncated = False
    for row in _checked(events, checkpoint):
        if row["event"] != "PowerplayMerits" or not begin <= row["moment"] < finish:
            continue
        raw = _integer(row["ev"].get("MeritsGained"))
        amount = (
            real.get(row["event_id"], 0) if raw is not None and row["event_id"] not in counter_unavailable else None
        )
        left, right = (
            bisect_left(source_moments, row["moment"] - window),
            bisect_right(source_moments, row["moment"] + window),
        )
        remaining = max(0, rules.combat.max_association_links - association_links)
        association_complete = right - left <= remaining
        nearby = sources[left : min(right, left + remaining)]
        association_links += len(nearby)
        association_truncated |= not association_complete
        candidates = [source for source in nearby if source["event"] in REWARDS and _window(rules, source, row)]
        crimes = [source for source in nearby if source["event"] == "CommitCrime" and _window(rules, source, row)]
        competing = [
            source for source in nearby if source["event"] in NONCOMBAT_SOURCES and _window(rules, source, row)
        ]
        passage = passage_for.get(row["event_id"])
        crosses_boundary = any(
            passage_for.get(source["event_id"]) is not passage for source in candidates + competing + crimes
        )
        likely_crime = (
            len(crimes) == 1
            and not crosses_boundary
            and crimes[0]["crime_eligible"]
            and location_for.get(crimes[0]["event_id"]) == location_for.get(row["event_id"])
        )
        if likely_crime and crimes[0]["scan_ineligible"]:
            # A nearby completed scan need not refer to the victim. It cannot
            # explain this payment where the activity catalogue rules it out.
            competing = [source for source in competing if source["event"] != "ShipTargeted"]
        if raw is None:
            classification = "invalid_gain"
        elif amount is None:
            classification = "counter_unreconciled"
        elif amount == 0:
            classification = "reconciled_zero"
        elif not association_complete:
            classification = "ambiguous"
        elif crimes and row["event_id"] in weekly:
            classification = "assignment_probable"
        elif crimes:
            classification = "crime_candidate" if likely_crime and not (candidates or competing) else "ambiguous"
        elif candidates and (competing or crosses_boundary):
            classification = "ambiguous"
        elif candidates:
            classification = "combat_candidate"
        elif competing:
            classification = "noncombat_candidate"
        elif row["event_id"] in weekly:
            classification = "assignment_probable"
        else:
            classification = "unattributed"
        entry = {
            "event_id": row["event_id"],
            "event": row["event"],
            "at": row["timestamp"],
            "passage_id": passage["id"] if passage else None,
            "raw_merits": raw,
            "reconciled_merits": amount,
            "classification": classification,
            "candidate_event_ids": [source["event_id"] for source in candidates + crimes],
            "competing_event_ids": [source["event_id"] for source in competing],
            "reason": (
                "invalid_native_gain"
                if raw is None
                else "counter_block_limit_reached"
                if amount is None
                else "association_limit_reached"
                if not association_complete
                else "temporal_candidates_not_causal_identity"
            ),
            "association_complete": association_complete,
            "payload_unavailable": row["payload_unavailable"],
            "power": row["ev"].get("Power"),
            "system_address": location_for.get(row["event_id"]),
            "source_details": [
                {
                    "event_id": source["event_id"],
                    "event": source["event"],
                    "at": source["timestamp"],
                    "relation": "competing" if source["event"] in NONCOMBAT_SOURCES else "candidate",
                }
                for source in candidates + crimes + competing
            ],
        }
        ledger.append(entry)
        if passage:
            _add_gain(passage["merits"], entry)
            if amount is None and entry["reason"] not in passage["reasons"]:
                passage["reasons"].append(entry["reason"])
    passages = [
        passage
        for passage in passages
        if _moment(passage["observed_until"]) >= begin and _moment(passage["start"]) < finish
    ]
    retained_ids = {passage["id"] for passage in passages}
    ledger.sort(key=lambda entry: (_moment(entry["at"]), entry["event_id"]))
    ledger_order = [(_moment(entry["at"]), entry["event_id"]) for entry in ledger]
    for passage in passages:
        passage["rates"] = _rates(passage["counts"], passage["merits"], passage["duration_seconds"])
    for trip in cycles:
        trip["scope_matches"] = all(identity in retained_ids for identity in trip["passage_ids"])
        if not trip["closed"]:
            trip["partial"] = True
            if "end_not_observed" not in trip["reasons"]:
                trip["reasons"].append("end_not_observed")
        left = bisect_left(ledger_order, (_moment(trip["start"]), trip["start_event_id"]))
        right = bisect_left(ledger_order, (_moment(trip["end"] or _stamp(finish)), trip["end_event_id"] or math.inf))
        for entry in ledger[left:right]:
            if entry["event"] == "PowerplayMerits":
                _add_gain(trip["merits"], entry)
            elif entry["classification"] == "reward":
                trip["counts"][entry["event"]] += 1
        trip["rates"] = _rates(trip["counts"], trip["merits"], trip["duration_seconds"])
    ctx["cycle"] = cycle_id(finish)
    checks = _counter_checks(events, real)
    counter_coverage = _counter_coverage(events, checks, begin, finish)
    if counter_unavailable:
        counter_coverage["counter_reconciliation_complete"] = False
    result = {
        "method_version": METHOD_VERSION,
        "profiles": {"current": current, "history": profiles},
        "passages": passages,
        "cycles": [trip for trip in cycles if trip["passage_ids"] and trip["scope_matches"]],
        "ledger": ledger,
        "context": ctx,
        "proposals": [],
        "start": _stamp(begin),
        "end": _stamp(finish),
        "computed_at": _stamp(computed),
        "coverage": {
            "event_count": len(events),
            "invalid_event_count": invalid,
            "truncated": payload_coverage["row_limit_reached"],
            "precontext_count": sum(row["moment"] < begin for row in events),
            "history_days": rules.combat.history_days,
            "max_events": rules.combat.max_events,
            "retention_signature": RETENTION_SIGNATURE,
            "context_complete": False,
            "reasons": ["effective_participants_unknown", "exclusive_combat_payment_unknown"],
            "counter_checks": checks,
            **counter_coverage,
            **payload_coverage,
            "association_links": association_links,
            "max_association_links": rules.combat.max_association_links,
            "association_truncated": association_truncated,
            "counter_truncated": bool(counter_unavailable),
            "max_counter_block_events": rules.combat.max_counter_block_events,
            "assignment_context_truncated": assignment_truncated,
        },
    }
    for field, reason in (
        ("row_limit_reached", "event_limit_reached"),
        ("association_truncated", "association_limit_reached"),
        ("payload_budget_exceeded", "payload_budget_exceeded"),
        ("counter_truncated", "counter_block_limit_reached"),
        ("assignment_context_truncated", "assignment_context_incomplete"),
    ):
        if result["coverage"][field]:
            result["coverage"]["reasons"].append(reason)
    return result


def _select_system(result: dict[str, Any], address: int | None, checkpoint: Callable[[], None] | None) -> None:
    """Keep trip totals computed across all systems, with only fully local trips in a sheet."""
    if address is not None:
        result["passages"] = [p for p in _checked(result["passages"], checkpoint) if p["system_address"] == address]
        local_ids = {p["id"] for p in result["passages"]}
        result["cycles"] = [
            trip for trip in _checked(result["cycles"], checkpoint) if local_ids.issuperset(trip["passage_ids"])
        ]
        result["ledger"] = [
            entry for entry in _checked(result["ledger"], checkpoint) if entry.get("system_address") == address
        ]
    result["groups"] = _groups(result["passages"])
    # The compact sheet cache omits the passages themselves. Keep only the
    # latest observation of each local site type, without links into that graph.
    recent = {}
    for passage in reversed(result["passages"]):
        site = passage["kind"]
        if site not in LOCAL_COMBAT_SITES or site in recent:
            continue
        count = sum(passage["counts"].values())
        recent[site] = {
            "kind": site,
            "start": passage["start"],
            "duration_seconds": passage["duration_seconds"],
            "bounties": passage["counts"]["Bounty"],
            "bonds": passage["counts"]["FactionKillBond"] + passage["counts"]["CapShipBond"],
            "credits": passage["credits"] if count and passage["credit_known_count"] == count else None,
            "crime_candidate": passage["merits"]["crime_candidate"],
        }
    result["recent_local_sites"] = list(recent.values())


def _bounded_row(row: sqlite3.Row | None, budget: list[int], rules: GameRules) -> dict[str, Any] | None:
    """Keep event metadata after a payload quota is reached, without decoding it."""
    if row is None:
        return None
    value = dict(row)
    size = value["payload_bytes"] or 0
    if value["payload_omitted"] or size > rules.combat.max_total_payload_bytes - budget[0]:
        value["payload"] = None
        value["payload_omitted"] = True
    else:
        budget[0] += size
    return value


def _read_history_rows(conn, rules, begin, finish, computed, window):
    """Read a bounded event window and the finite context needed before it."""
    lower_dt = begin - window
    upper_dt = min(computed, finish + window) + timedelta(seconds=1)
    lower = lower_dt.isoformat(timespec="microseconds")
    upper = upper_dt.isoformat(timespec="microseconds")
    # Keep indexed native-date predicates broad enough for all supported offsets.
    lower_day = (lower_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    upper_day = (upper_dt + timedelta(days=2)).strftime("%Y-%m-%d")
    seed_upper_day = (lower_dt + timedelta(days=2)).strftime("%Y-%m-%d")
    placeholders = ",".join("?" for _ in EVENTS)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(journal_events)")}
    identity_columns = ",".join(
        field if field in columns else f"NULL AS {field}" for field in ("commander_scope", "fleet_ship_id")
    )
    selected = (
        f"event_id,file_id,line_no,timestamp,event,system_address,star_system,{identity_columns},"
        f"CASE WHEN length(CAST(payload AS BLOB)) <= {rules.combat.max_payload_bytes} THEN payload END AS payload,"
        "length(CAST(payload AS BLOB)) AS payload_bytes,"
        f"CASE WHEN length(CAST(payload AS BLOB)) > {rules.combat.max_payload_bytes} "
        "THEN 1 ELSE 0 END AS payload_omitted"
    )
    events = f"(SELECT *, {_SQL_UTC_KEY} AS combat_at FROM journal_events)"
    payload_budget = [0]
    rows = [
        _bounded_row(row, payload_budget, rules)
        for row in conn.execute(
            # Sort small keys before fetching the retained payloads, in the same
            # snapshot and exact order used to charge their cumulative quota.
            f"WITH chosen AS MATERIALIZED (SELECT event_id AS chosen_id, combat_at FROM {events}"
            f" WHERE event IN ({placeholders}) AND timestamp >= ?"
            " AND timestamp < ? AND combat_at >= ? AND combat_at < ?"
            " ORDER BY combat_at DESC,event_id DESC LIMIT ?)"
            f" SELECT {selected} FROM chosen CROSS JOIN journal_events ON event_id=chosen_id"
            " ORDER BY chosen.combat_at DESC,chosen_id DESC",
            (*sorted(EVENTS), lower_day, upper_day, lower, upper, rules.combat.max_events + 1),
        )
    ]
    truncated = len(rows) > rules.combat.max_events
    rows = rows[: rules.combat.max_events]
    seeds: dict[int, dict[str, Any]] = {}
    for family in SEED_FAMILIES:
        places = ",".join("?" for _ in family)
        row = conn.execute(
            f"SELECT {selected} FROM {events} WHERE event IN ({places}) AND timestamp < ?"
            " AND combat_at < ? ORDER BY combat_at DESC,event_id DESC LIMIT 1",
            (*family, seed_upper_day, lower),
        ).fetchone()
        if row is not None:
            seeds[int(row["event_id"])] = _bounded_row(row, payload_budget, rules)
    ship_seeds = [
        row for row in seeds.values() if row["event"] in ("LoadGame", "Loadout", "ShipyardSwap", "ShipyardNew")
    ]
    if ship_seeds:
        latest_ship = max(ship_seeds, key=lambda row: (_moment(row["timestamp"]), row["event_id"]))
        payload = _payload(latest_ship["payload"]) or {}
        identity = _integer(payload.get("ShipID"))
        if identity is not None:
            matching = conn.execute(
                f"SELECT {selected} FROM {events} WHERE event = 'Loadout' AND timestamp < ?"
                " AND combat_at < ? AND json_extract(payload,'$.ShipID') = ?"
                " ORDER BY combat_at DESC,event_id DESC LIMIT 1",
                (seed_upper_day, lower, identity),
            ).fetchone()
            if matching is not None:
                seeds[int(matching["event_id"])] = _bounded_row(matching, payload_budget, rules)
    anchor = conn.execute(
        f"SELECT {selected} FROM {events} WHERE event = 'Powerplay' AND timestamp < ?"
        " AND combat_at < ? ORDER BY combat_at DESC,event_id DESC LIMIT 1",
        (seed_upper_day, lower),
    ).fetchone()
    counter_truncated = False
    if anchor is not None:
        seeds[int(anchor["event_id"])] = _bounded_row(anchor, payload_budget, rules)
        budget = max(0, rules.combat.max_events - len(rows))
        prior = [
            _bounded_row(row, payload_budget, rules)
            for row in conn.execute(
                f"SELECT {selected} FROM {events} WHERE event IN ('Powerplay','PowerplayMerits',"
                "'PowerplayJoin','PowerplayLeave','PowerplayDefect') AND timestamp >= ? AND timestamp < ?"
                " AND combat_at >= ? AND combat_at < ?"
                " ORDER BY combat_at DESC,event_id DESC LIMIT ?",
                (
                    (_moment(anchor["timestamp"]) - timedelta(days=1)).strftime("%Y-%m-%d"),
                    seed_upper_day,
                    _utc_key(anchor["timestamp"]),
                    lower,
                    budget + 1,
                ),
            )
        ]
        counter_truncated = len(prior) > budget
        for row in prior[:budget]:
            seeds[int(row["event_id"])] = row
    return list(seeds.values()) + rows, truncated, counter_truncated


def _load_snapshot(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    start: datetime | str | None = None,
    end: datetime | str | None = None,
    now: datetime | str,
    power: str,
    system_address: int | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Derive local evidence and proposals from one journal snapshot."""
    computed = _moment(now)
    finish = min(_moment(end), computed) if end is not None else computed
    floor = computed - timedelta(days=rules.combat.history_days)
    begin = max(_moment(start), floor) if start is not None else floor
    if finish < begin:
        raise ValueError("combat end precedes retained history")
    window = _pairing_window(rules)
    owner = _active_profiles.get()
    context = None
    result = None
    truncated = counter_truncated = False
    if owner is not None and owner.max_history_bytes > 0 and start is None and end is None and begin < finish:
        context = _history_context(conn, rules, finish, power)
        if context is not None:
            result = owner.history_before_read(conn, context, begin, finish, window, checkpoint)
    if result is None:
        if checkpoint:
            checkpoint()
        rows, truncated, counter_truncated = _read_history_rows(conn, rules, begin, finish, computed, window)
        if owner is not None and context is not None and not (truncated or counter_truncated):
            result = owner.current_history(context, rows, rules, begin, finish, power, checkpoint)
        else:
            result = _derive_history(rows, rules, begin, finish, computed, power, checkpoint)
    _select_system(result, system_address, checkpoint)
    result["coverage"]["truncated"] |= truncated or counter_truncated
    try:
        stored = conn.execute("SELECT value FROM meta WHERE key = 'retention_signature'").fetchone()
    except sqlite3.OperationalError:
        stored = None
    signature = stored[0] if stored is not None else None
    result["coverage"]["stored_retention_signature"] = signature
    result["coverage"]["retention_complete"] = signature == RETENTION_SIGNATURE
    try:
        dataset = conn.execute("SELECT value FROM meta WHERE key=?", (fleet.DATASET_KEY,)).fetchone()
    except sqlite3.OperationalError:
        dataset = None
    result["effort_dataset_id"] = dataset[0] if dataset is not None else None
    if signature != RETENTION_SIGNATURE:
        result["coverage"]["reasons"].append("retention_replay_not_confirmed")
    if truncated:
        result["coverage"]["reasons"].append("event_limit_reached")
    if counter_truncated:
        result["coverage"]["reasons"].append("counter_anchor_incomplete")
        result["coverage"]["counter_reconciliation_complete"] = False
    if start is not None and _moment(start) < floor:
        result["coverage"]["reasons"].append("history_clipped")
    result["proposals"] = [proposal(result, kind=kind) for kind in ("powerplay_cz", "operation")]
    return result


def load(
    conn: sqlite3.Connection,
    rules: GameRules,
    *,
    start: datetime | str | None = None,
    end: datetime | str | None = None,
    now: datetime | str,
    power: str,
    system_address: int | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Read one coherent SQLite snapshot, including finite context before the range.

    The savepoint establishes a read snapshot and neither changes the schema nor
    writes observations. It also works inside an existing caller transaction.
    """
    conn.create_function("combat_utc_key", 1, _utc_key, deterministic=True)
    conn.execute("SAVEPOINT combat_read_snapshot")
    try:
        return _load_snapshot(
            conn,
            rules,
            start=start,
            end=end,
            now=now,
            power=power,
            system_address=system_address,
            checkpoint=checkpoint,
        )
    finally:
        conn.execute("RELEASE combat_read_snapshot")


LOCAL_ESTIMATE_METHOD = "combat-local-v1"
_LOCAL_CONTEXT_FIELDS = (
    "zone_type",
    "powers",
    "state",
    "cycle",
    "camp",
    "social_mode",
    "team_state",
    "crew_state",
    "fighter_state",
    "player_role",
    "equipment_state",
)
_LOCAL_SITE_FIELDS = (
    "zone_type",
    "zone_current",
    "powers",
    "state",
    "cycle",
    "camp",
    "power",
    "power_source",
    "at",
    "zone_at",
)


def _local_known(value: Any) -> bool:
    return value not in (None, "", "unknown", "mixed", [])


def _local_profile(profile: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if profile is None:
        return None
    fields = (
        "ship",
        "ship_id",
        "at",
        "source_event_id",
        "signature",
        "known_weapon_count",
        "weapon_count",
        "coverage_complete",
        "unknown_weapon_slots",
        "unknown_module_slots",
    )
    result = {field: deepcopy(profile.get(field)) for field in fields}
    result.update(
        known_nominal_dps=_number(profile.get("known_nominal_dps")),
        total_nominal_dps=_number(profile.get("total_nominal_dps")),
        sustained_dps=None,
        applied_dps=None,
    )
    return result


def _local_comparison(
    group: Mapping[str, Any], context: Mapping[str, Any], profile: Mapping[str, Any] | None
) -> dict[str, Any]:
    matches, differences, unknown = [], [], []
    for field in _LOCAL_CONTEXT_FIELDS:
        if field in ("cycle", "equipment_state"):
            continue
        observed, current = group.get(field), context.get(field)
        if not _local_known(observed) or not _local_known(current):
            unknown.append(field)
        elif (sorted(observed) if field == "powers" else observed) == (
            sorted(current) if field == "powers" else current
        ):
            matches.append(field)
        else:
            differences.append(field)
    signatures = group.get("build_signatures") or []
    signature = profile.get("signature") if profile else None
    if (
        group.get("equipment_state") != "received"
        or context.get("equipment_state") != "received"
        or len(signatures) != 1
        or not signatures[0]
        or not signature
    ):
        unknown.append("build_signature")
    elif signatures == [signature]:
        matches.append("build_signature")
    else:
        differences.append("build_signature")
    cycle_match = bool(_local_known(context.get("cycle")) and context["cycle"] == group.get("cycle"))
    cycle_difference = bool(_local_known(context.get("cycle")) and _local_known(group.get("cycle")) and not cycle_match)
    return {
        "matches": matches,
        "differences": differences,
        "unknown": unknown,
        "cycle_match": cycle_match,
        "cycle_difference": cycle_difference,
        "context_changes": deepcopy(group.get("context_changes") or []),
    }


def selected_effort_reference(
    data: Mapping[str, Any],
    selected: Mapping[str, Any],
    *,
    system_address: int,
    power: str,
    capture: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Describe the latest attributable native trip, independently of rewards.

    Fleet owns admitted configuration/continuity. The caller must qualify its
    fleet and combat reads after the outer guide snapshot has actually ended.
    This pure projection neither reads another source nor computes a new rate.
    """
    if CACHE_OMITTED_PASSAGES in data:
        raise ValueError("A complete combat snapshot is required")
    key = selected.get("selection_key")
    profile = _local_profile(selected.get("weapon_profile")) or {}
    admitted_values = selected.get("admissible_loadout_ids") or []
    if (
        selected.get("status") != "received"
        or not isinstance(key, (list, tuple))
        or len(key) != 4
        or any(not isinstance(value, str) or not value for value in (key[0], key[1], key[3]))
        or type(key[2]) is not int
        or key[2] < 0
        or not admitted_values
        or any(type(identity) is not int for identity in admitted_values)
        or type(system_address) is not int
    ):
        return None
    result = {
        "method_version": "selected_combat_effort_reference_1",
        "basis": "received_undock_dock_interval",
        "status": "unknown",
        "selected_key": list(key),
        "loadout_ref": deepcopy(selected.get("loadout_ref")),
        "signature": profile.get("signature"),
        "profile_event_ids": [],
        "cycle_id": None,
        "start_event_id": None,
        "end_event_id": None,
        "started_at": None,
        "ended_at": None,
        "elapsed_seconds": None,
        "in_zone_seconds": None,
        "zone_intervals": [],
        "observed_at": None,
        "context": None,
        "search_interdiction": None,
        "rearm_repair": None,
        "unique_victims": None,
        "coverage": {"complete": False, "reason_codes": [], "capture": deepcopy(capture)},
    }
    reasons = result["coverage"]["reason_codes"]
    if not isinstance(profile.get("signature"), str) or not profile["signature"]:
        reasons.append("effort_configuration_unknown")
        return result
    if not capture or capture.get("complete") is not True:
        reasons.extend((capture or {}).get("reason_codes") or ["effort_capture_unknown"])
        return result
    coverage = data.get("coverage") or {}
    if (
        coverage.get("row_limit_reached")
        or "event_limit_reached" in (coverage.get("reasons") or [])
        or (coverage.get("truncated") and not coverage.get("counter_truncated"))
    ):
        reasons.append("effort_event_limit_reached")
    if coverage.get("invalid_event_count") or coverage.get("payload_budget_exceeded"):
        reasons.append("effort_event_payload_unknown")
    if coverage.get("retention_complete") is not True:
        reasons.append("effort_retention_unknown")
    if "history_clipped" in (coverage.get("reasons") or []):
        reasons.append("effort_history_clipped")
    if data.get("effort_dataset_id") != key[0]:
        reasons.append("effort_dataset_unknown")
    if reasons:
        return result
    admitted = set(admitted_values)
    passages = {item["id"]: item for item in data.get("passages") or []}
    rejected = []
    candidates = []
    for trip in data.get("cycles") or []:
        known = [passages[identity] for identity in trip.get("passage_ids") or [] if identity in passages]
        if not any(
            item.get("kind") == "powerplay_cz"
            and item.get("system_address") == system_address
            and canonical_power(item.get("power") or "") == canonical_power(power)
            for item in known
        ):
            continue
        evidence = trip.get("effort_evidence") or {}
        failures = list(evidence.get("reason_codes") or [])
        if not trip.get("closed") or trip.get("partial") or trip.get("duration_seconds") is None:
            failures.append("effort_trip_incomplete")
        if evidence.get("commander_scopes") != [key[1]] or evidence.get("ship_ids") != [key[2]]:
            failures.append("effort_identity_unknown")
        identities = evidence.get("profile_event_ids") or []
        sources = evidence.get("profiles") or []
        if (
            not identities
            or any(type(identity) is not int or identity not in admitted for identity in identities)
            or not sources
            or any(item.get("commander_scope") != key[1] or item.get("fleet_ship_id") != key[2] for item in sources)
        ):
            failures.append("effort_configuration_not_admitted")
        if (
            evidence.get("modes") != ["MainGame"]
            or evidence.get("equipment_states") != ["received"]
            or evidence.get("signatures") != [profile.get("signature")]
        ):
            failures.append("effort_configuration_changed_or_unknown")
        if not sources or _moment(sources[0]["timestamp"]) >= _moment(trip["start"]):
            failures.append("effort_departure_profile_unknown")
        if len(known) != len(trip.get("passage_ids") or []):
            failures.append("effort_zone_capture_unknown")
        if failures:
            rejected.extend(failures)
        else:
            candidates.append((trip, known, evidence))
    if not candidates:
        reasons.extend(dict.fromkeys(rejected or ["effort_complete_trip_missing"]))
        return result
    trip, known, evidence = max(candidates, key=lambda item: (_moment(item[0]["end"]), item[0]["end_event_id"]))
    intervals = [
        {
            "passage_id": item["id"],
            "start_event_id": item.get("start_event_id"),
            "end_event_id": item.get("end_event_id"),
            "started_at": item.get("start"),
            "ended_at": item.get("end"),
            "seconds": item.get("duration_seconds"),
            "kind": item.get("kind"),
            "system_address": item.get("system_address"),
            "partial": item.get("partial"),
        }
        for item in known
    ]
    ordered = sorted(known, key=lambda item: _moment(item["start"]))
    zones_complete = all(
        item.get("kind") == "powerplay_cz"
        and item.get("closed") is True
        and not item.get("partial")
        and item.get("duration_seconds") is not None
        and item.get("end")
        and _moment(trip["start"]) <= _moment(item["start"]) <= _moment(item["end"]) <= _moment(trip["end"])
        for item in ordered
    )
    if zones_complete:
        zones_complete = all(
            _moment(left["end"]) <= _moment(right["start"]) for left, right in zip(ordered, ordered[1:], strict=False)
        )
    if not zones_complete:
        reasons.append("effort_zone_interval_incomplete")
    result.update(
        status="received" if zones_complete else "partial",
        cycle_id=trip["id"],
        start_event_id=trip["start_event_id"],
        end_event_id=trip["end_event_id"],
        started_at=trip["start"],
        ended_at=trip["end"],
        observed_at=trip["end"],
        elapsed_seconds=trip["duration_seconds"],
        in_zone_seconds=sum(item["duration_seconds"] for item in known) if zones_complete else None,
        zone_intervals=intervals,
        profile_event_ids=list(evidence["profile_event_ids"]),
        identity_events=deepcopy(evidence["events"]),
        profiles=deepcopy(evidence["profiles"]),
        context={
            "scope": "received_zone_passages",
            "outside_zones": "unknown",
            "passages": [
                {
                    **{field: deepcopy(item.get(field)) for field in _LOCAL_CONTEXT_FIELDS},
                    "passage_id": item["id"],
                    "kind": item.get("kind"),
                    "system_address": item.get("system_address"),
                    "power": item.get("power"),
                    "started_at": item.get("start"),
                    "ended_at": item.get("end"),
                }
                for item in known
            ],
        },
    )
    result["coverage"]["complete"] = zones_complete
    return result


def selected_reward_reference(
    data: Mapping[str, Any],
    selected: Mapping[str, Any],
    *,
    system_address: int,
    power: str,
) -> dict[str, Any] | None:
    """Describe received CZ rewards for one exact admitted ship configuration.

    This projection consumes the bounded native snapshot. It neither changes the
    merit reference nor interprets reward notifications as distinct victims.
    Configuration and continuity are filtered before choosing a contextual
    stratum; payment calculability and yield do not participate in that choice.
    """
    if CACHE_OMITTED_PASSAGES in data:
        raise ValueError("A complete combat snapshot is required")
    key = selected.get("selection_key")
    profile = _local_profile(selected.get("weapon_profile"))
    admitted = selected.get("admissible_loadout_ids") or []
    if (
        selected.get("status") != "received"
        or not isinstance(key, (list, tuple))
        or len(key) != 4
        or any(not isinstance(value, str) or not value for value in (key[0], key[1], key[3]))
        or type(key[2]) is not int
        or key[2] < 0
        or not profile
        or not profile.get("signature")
        or not admitted
        or any(type(identity) is not int for identity in admitted)
        or type(system_address) is not int
    ):
        return None
    admitted_ids = set(admitted)
    passages = {item["id"]: item for item in data.get("passages") or []}
    context = dict(data.get("context") or {})
    context["equipment_state"] = "received"
    candidates = []
    for index, group in enumerate(data.get("groups") or []):
        known = [passages[pid] for pid in group.get("passage_ids") or [] if pid in passages]
        identities = list(dict.fromkeys(identity for item in known for identity in item.get("profile_event_ids") or []))
        if (
            group.get("kind") != "powerplay_cz"
            or group.get("system_address") != system_address
            or canonical_power(group.get("power") or "") != canonical_power(power)
            or group.get("equipment_state") != "received"
            or group.get("build_signatures") != [profile["signature"]]
            or not known
            or len(known) != len(group.get("passage_ids") or [])
            or not identities
            or any(type(identity) is not int or identity not in admitted_ids for identity in identities)
        ):
            continue
        comparison = _local_comparison(group, context, profile)
        rank = (
            bool(group.get("complete_count")),
            not comparison["differences"],
            len(comparison["matches"]),
            comparison["cycle_match"],
            _local_recency(group, passages),
            _number(group.get("duration_seconds")) or 0,
            -index,
        )
        candidates.append((rank, index, group, known, identities, comparison))
    if not candidates:
        return None
    _, index, group, known, identities, comparison = max(candidates, key=lambda item: item[0])
    complete = [item for item in known if item.get("duration_seconds") is not None]
    complete_ids = {item["id"] for item in complete}
    rewards = [
        item
        for item in data.get("ledger") or []
        if item.get("passage_id") in complete_ids and item.get("classification") == "reward"
    ]
    coverage = data.get("coverage") or {}
    reasons = []
    if (
        coverage.get("row_limit_reached")
        or "event_limit_reached" in (coverage.get("reasons") or [])
        or (coverage.get("truncated") and not coverage.get("counter_truncated"))
    ):
        reasons.append("event_limit_reached")
    if coverage.get("invalid_event_count"):
        reasons.append("invalid_events_observed")
    if coverage.get("payload_budget_exceeded") or any(item.get("payload_unavailable") for item in rewards):
        reasons.append("payload_budget_exceeded")
    if coverage.get("retention_complete") is not True:
        reasons.append("retention_coverage_unknown")
    if "history_clipped" in (coverage.get("reasons") or []):
        reasons.append("history_clipped")
    capture_complete = not reasons
    seconds = _number(group.get("duration_seconds"))
    value = _number((group.get("rates") or {}).get("reward_events_per_hour"))
    return {
        "method_version": "selected_combat_reward_reference_1",
        "family": "powerplay_cz",
        "basis": "received_reward_events",
        "selected_key": list(key),
        "loadout_ref": deepcopy(selected.get("loadout_ref")),
        "signature": profile["signature"],
        "profile_event_ids": identities,
        "native_group_index": index,
        "passage_ids": [item["id"] for item in known],
        "reward_event_ids": [item["event_id"] for item in rewards],
        "counts": deepcopy(group.get("counts") or {}),
        "reward_event_count": sum((group.get("counts") or {}).values()),
        "reward_events_per_hour": value if capture_complete and seconds and seconds > 0 else None,
        "duration": {
            "kind": "typed_zone_passages",
            "seconds": seconds,
            "complete_count": group.get("complete_count"),
            "partial_count": group.get("partial_count"),
            "zero_reward_count": group.get("zero_reward_count"),
            "intervals": [
                {
                    "passage_id": item["id"],
                    "start_event_id": item.get("start_event_id"),
                    "end_event_id": item.get("end_event_id"),
                    "started_at": item.get("start"),
                    "ended_at": item.get("end"),
                    "seconds": item.get("duration_seconds"),
                }
                for item in complete
            ],
        },
        "effort": {
            "in_zone": "received" if seconds and seconds > 0 else "unknown",
            "search_interdiction": "unknown",
            "departure_docking": "unknown",
        },
        "unique_victims": None,
        "kills_per_hour": None,
        "observed_at": _local_recency(group, passages) or None,
        "context": {field: deepcopy(group.get(field)) for field in _LOCAL_CONTEXT_FIELDS},
        "comparison": comparison,
        "coverage": {
            "complete": capture_complete,
            "reason_codes": reasons,
            "range_start": data.get("start"),
            "range_end": data.get("end"),
        },
    }


def _local_value(group: Mapping[str, Any]) -> tuple[float | None, int | float | None, list[str]]:
    merits = group.get("merits") or {}
    reasons = []
    seconds = _number(group.get("duration_seconds"))
    if seconds is None or seconds <= 0 or not group.get("complete_count"):
        reasons.append("complete_duration_unknown")
    if not merits.get("has_observed_payment"):
        reasons.append("payment_not_observed")
    if merits.get("unreconciled_gain_count"):
        reasons.append("selected_gain_unreconciled")
    amounts = [merits.get(field) for field in ("reconciled", "excluded", "assignment_probable")]
    valid = all(isinstance(amount, int) and not isinstance(amount, bool) and amount >= 0 for amount in amounts)
    numerator = amounts[0] - amounts[1] - amounts[2] if valid else None
    if numerator is None or numerator < 0:
        reasons.append("selected_merit_amount_invalid")
        numerator = None
    value = _number((group.get("rates") or {}).get("passage_merits_per_hour"))
    if value is None and not reasons:
        reasons.append("selected_rate_not_representable")
    return (None if reasons else value), numerator, reasons


def _local_recency(group: Mapping[str, Any], passages: Mapping[int, Mapping[str, Any]]) -> str:
    known = [passages[identity] for identity in group.get("passage_ids") or [] if identity in passages]
    if known:
        dates = [_utc_key(passage.get("end")) for passage in known if passage.get("duration_seconds") is not None]
        return max((date for date in dates if date is not None), default="")
    return (_utc_key(group.get("last_at")) or "") if group.get("complete_count") else ""


def local_estimate(
    data: Mapping[str, Any],
    *,
    system_address: int | None,
    power: str,
    candidate_context: Mapping[str, Any] | None = None,
    current_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Expose a local CZ reference and a conditional extrapolation as facts only.

    ``data`` is an already bounded combat snapshot. No I/O, real clock, storage,
    score, tariff or equipment scaling is used. Site facts require an explicit
    matching system_address. candidate_context overrides matching local site
    facts; current_context supplies player mode/team/equipment and otherwise
    defaults to the snapshot context. A supplied empty context stays unknown.
    The snapshot current profile remains separate from historical profiles.

    Select one stratum by calculability, known context compatibility, matching
    cycle, latest complete observation and duration, in that order. Never select
    by yield or merge different strata. Unknown comparisons qualify an estimate;
    established differences keep the historical reference without extrapolation.
    """
    if CACHE_OMITTED_PASSAGES in data:
        raise ValueError("A complete combat snapshot is required")
    address_valid = isinstance(system_address, int) and not isinstance(system_address, bool) and system_address >= 0
    requested_power = canonical_power(power) if power else None
    player = dict(data.get("context") or {}) if current_context is None else dict(current_context)
    candidate = dict(candidate_context or {})
    site = (
        {field: player[field] for field in _LOCAL_SITE_FIELDS if field in player}
        if address_valid and player.get("system_address") == system_address
        else {}
    )
    if address_valid and candidate.get("system_address") == system_address:
        site.update({field: candidate[field] for field in _LOCAL_SITE_FIELDS if field in candidate})
    context = {field: player.get(field) for field in _LOCAL_CONTEXT_FIELDS if field not in _LOCAL_SITE_FIELDS}
    context.update(site)
    if "cycle" not in site:
        context["cycle"] = player.get("cycle")
        if not _local_known(context["cycle"]) and _utc_key(data.get("computed_at")):
            context["cycle"] = cycle_id(_moment(data["computed_at"]))
    profiles = data.get("profiles") or {}
    current_profile = _local_profile(profiles.get("current"))
    if current_profile and "equipment_state" not in player:
        context["equipment_state"] = "unknown"
    no_weapons = bool(
        current_profile
        and current_profile["coverage_complete"] is True
        and current_profile["weapon_count"] == 0
        and not current_profile["unknown_module_slots"]
    )
    reasons, conditions = [], []
    if not address_valid:
        reasons.append("consulted_system_unknown")
    if not requested_power:
        reasons.append("requested_power_unknown")
    if not site.get("zone_type") or site.get("zone_current") is not True:
        conditions.append("confirm_current_typed_zone")
    if not _local_known(site.get("camp")):
        conditions.append("confirm_chosen_camp")
    if not site.get("powers") or site.get("power_source") == "request":
        conditions.append("confirm_local_power_context")
    blockers = []
    if player.get("mode") == "Operation":
        blockers.append("current_activity_family_mismatch")
    if site.get("power") and canonical_power(site["power"]) != requested_power:
        blockers.append("current_power_mismatch")
    if site.get("powers") and requested_power not in [canonical_power(value) for value in site["powers"]]:
        blockers.append("player_power_not_in_observed_powers")
    if no_weapons:
        blockers.append("no_offensive_weapons")
    candidates = []
    passage_index = {passage["id"]: passage for passage in data.get("passages") or []}
    for index, group in enumerate(data.get("groups") or []):
        if (
            not address_valid
            or not requested_power
            or group.get("kind") != "powerplay_cz"
            or group.get("system_address") != system_address
            or canonical_power(group.get("power") or "") != requested_power
        ):
            continue
        value, numerator, value_reasons = _local_value(group)
        comparison = _local_comparison(group, context, current_profile)
        # Unknowns are not matches. Established differences sort after compatible strata.
        recency = _local_recency(group, passage_index)
        rank = (
            value is not None,
            not comparison["differences"],
            len(comparison["matches"]),
            comparison["cycle_match"],
            recency or "",
            _number(group.get("duration_seconds")) or 0,
            -index,
        )
        candidates.append(
            {
                "index": index,
                "group": group,
                "value": value,
                "numerator": numerator,
                "value_reasons": value_reasons,
                "comparison": comparison,
                "rank": rank,
            }
        )
    candidates.sort(key=lambda entry: entry["rank"], reverse=True)
    selected = candidates[0] if candidates else None
    group = selected["group"] if selected else {}
    passage_ids = list(group.get("passage_ids") or [])
    selected_ids = set(passage_ids)
    passages = [passage for passage in data.get("passages") or [] if passage.get("id") in selected_ids]
    complete_ids = {passage["id"] for passage in passages if passage.get("duration_seconds") is not None}
    profile_ids = list(
        dict.fromkeys(identity for passage in passages for identity in passage.get("profile_event_ids") or [])
    )
    profile_id_set = set(profile_ids)
    historical_profiles = [
        _local_profile(profile)
        for profile in profiles.get("history") or []
        if profile.get("source_event_id") in profile_id_set
    ]
    entries = [entry for entry in data.get("ledger") or [] if entry.get("passage_id") in selected_ids]
    complete_entries = [entry for entry in entries if entry.get("passage_id") in complete_ids]
    source_events = [
        {
            field: deepcopy(entry.get(field))
            for field in (
                "event_id",
                "event",
                "at",
                "passage_id",
                "classification",
                "reason",
                "association_complete",
                "payload_unavailable",
            )
        }
        | {
            "candidate_event_ids": list(entry.get("candidate_event_ids") or []),
            "competing_event_ids": list(entry.get("competing_event_ids") or []),
            "source_details": [
                {field: source.get(field) for field in ("event_id", "event", "at", "relation")}
                for source in entry.get("source_details") or []
            ],
        }
        for entry in entries
    ]
    merits = {field: deepcopy((group.get("merits") or {}).get(field, default)) for field, default in _merits().items()}
    merits["exclusive_combat"] = None
    merits["weekly_exclusion_status"] = "probable_only" if merits.get("assignment_probable") else "not_identified"
    if selected:
        reasons.extend(selected["value_reasons"])
        if merits.get("ambiguous") or any(entry.get("competing_event_ids") for entry in complete_entries):
            reasons.append("competing_payment_sources")
        if merits.get("unattributed"):
            reasons.append("unattributed_payments")
        reasons.extend(("exclusive_combat_payment_unknown", "weekly_exclusion_not_proven"))
        if merits.get("assignment_probable"):
            reasons.append("probable_assignment_excluded")
        if merits.get("excluded"):
            reasons.append("noncombat_candidate_excluded")
        if group.get("payment_unknown_count"):
            reasons.append("some_payments_not_observed")
        if group.get("partial_count"):
            reasons.append("partial_passages_not_in_rate")
        power_sources = list(dict.fromkeys(passage.get("power_source") for passage in passages))
        if not power_sources or "request" in power_sources or None in power_sources:
            reasons.append("historical_power_context_unconfirmed")
    else:
        power_sources = []
        reasons.append("local_typed_cz_not_observed")
    coverage = data.get("coverage") or {}
    quality_fields = (
        "truncated",
        "invalid_event_count",
        "counter_reconciliation_complete",
        "counter_invalid_count",
        "retention_complete",
        "association_truncated",
        "payload_budget_exceeded",
        "counter_truncated",
        "assignment_context_truncated",
        "event_count",
        "history_days",
        "max_events",
        "association_links",
        "max_association_links",
        "max_payload_bytes",
        "max_total_payload_bytes",
        "max_counter_block_events",
    )
    quality = {field: deepcopy(coverage.get(field)) for field in quality_fields}
    coverage_reasons = []
    for field, code in (
        ("truncated", "event_limit_reached"),
        ("invalid_event_count", "invalid_events_observed"),
        ("counter_invalid_count", "counter_notifications_invalid"),
        ("association_truncated", "association_limit_reached"),
        ("payload_budget_exceeded", "payload_budget_exceeded"),
        ("counter_truncated", "counter_block_limit_reached"),
        ("assignment_context_truncated", "assignment_context_incomplete"),
    ):
        if coverage.get(field):
            coverage_reasons.append(code)
    if coverage.get("counter_reconciliation_complete") is not True:
        coverage_reasons.append("counter_reconciliation_incomplete")
    if coverage.get("retention_complete") is not True:
        coverage_reasons.append(
            "retention_replay_not_confirmed"
            if coverage.get("retention_complete") is False
            else "retention_coverage_unknown"
        )
    coverage_reasons.extend(
        code for code in coverage.get("reasons") or [] if code in ("history_clipped", "counter_anchor_incomplete")
    )
    reasons.extend(coverage_reasons)
    quality.update(
        provisional=bool(coverage_reasons),
        reason_codes=list(dict.fromkeys(coverage_reasons)),
        selected_association_complete=all(entry.get("association_complete") is not False for entry in complete_entries),
        selected_payload_complete=all(not entry.get("payload_unavailable") for entry in complete_entries),
    )
    if not quality["selected_association_complete"] and "association_limit_reached" not in reasons:
        reasons.append("association_limit_reached")
    if not quality["selected_payload_complete"] and "payload_budget_exceeded" not in reasons:
        reasons.append("payload_budget_exceeded")
    quality["provisional"] |= not quality["selected_association_complete"] or not quality["selected_payload_complete"]
    if blockers:
        eligibility = "unavailable"
    elif (
        address_valid
        and requested_power
        and site.get("zone_current") is True
        and site.get("zone_type")
        and _local_known(site.get("camp"))
        and site.get("powers")
        and not conditions
    ):
        eligibility = "applicable"
    elif selected or (address_valid and requested_power and site.get("zone_type")):
        eligibility = "conditional"
    else:
        eligibility = "unknown"
    comparison = (
        selected["comparison"]
        if selected
        else {
            "matches": [],
            "differences": [],
            "unknown": [],
            "cycle_match": False,
            "cycle_difference": False,
            "context_changes": [],
        }
    )
    if comparison["differences"]:
        reasons.append("known_context_difference")
    if comparison["unknown"] or comparison["context_changes"]:
        reasons.append("comparison_context_unknown")
        conditions.append("confirm_observed_context")
    if comparison["cycle_difference"]:
        reasons.append("historical_cycle_difference")
        conditions.append("confirm_cycle_stability")
    if group.get("equipment_state") == "synthesis_unknown" or player.get("equipment_state") == "synthesis_unknown":
        reasons.append("synthesis_effect_not_modelled")
    if current_profile is None:
        reasons.append("current_equipment_unknown")
    if any(profile and not profile["coverage_complete"] for profile in historical_profiles):
        reasons.append("nominal_dps_partial")
    reasons.extend(blockers)
    value = selected["value"] if selected else None
    estimate = value if eligibility != "unavailable" and not comparison["differences"] else None
    fit = (
        "different"
        if comparison["differences"] or blockers
        else "unknown"
        if comparison["unknown"] or comparison["context_changes"] or not selected
        else "matched_known_dimensions"
    )
    historical_context = {field: deepcopy(group.get(field)) for field in _LOCAL_CONTEXT_FIELDS}
    historical_context.update(
        power=group.get("power"),
        power_sources=power_sources,
        build_signatures=deepcopy(group.get("build_signatures") or []),
        context_changes=deepcopy(group.get("context_changes") or []),
    )
    sample = {
        field: deepcopy(group.get(field))
        for field in (
            "complete_count",
            "partial_count",
            "zero_reward_count",
            "payment_unknown_count",
            "duration_seconds",
            "first_at",
            "last_at",
        )
    }
    for field in ("complete_count", "partial_count", "zero_reward_count", "payment_unknown_count"):
        sample[field] = sample[field] or 0
    sample["duration_seconds"] = _number(sample["duration_seconds"])
    complete_dates = [passage.get("end") for passage in passages if passage.get("duration_seconds") is not None]
    sample["last_complete_at"] = max(complete_dates, key=lambda value: _utc_key(value) or "", default=None)
    rate_reasons = list(dict.fromkeys(reasons))
    return {
        "activity_key": "powerplay_cz",
        "family": "powerplay_cz",
        "system_address": system_address if address_valid else None,
        "power": requested_power,
        "computed_at": data.get("computed_at"),
        "method_version": LOCAL_ESTIMATE_METHOD,
        "eligibility": eligibility,
        "reason_codes": rate_reasons,
        "conditions": list(dict.fromkeys(conditions)),
        "historical_reference": {
            "value": value,
            "kind": "observed_passage",
            "numerator_merits": selected["numerator"] if selected else None,
            **sample,
            "context": historical_context,
            "provisional": quality["provisional"],
            "reason_codes": rate_reasons,
        },
        "current_estimate": {
            "value": estimate,
            "kind": "contextual_estimate",
            "confidence": "limited" if estimate is not None else "unknown",
            "context_fit": fit,
            "assumptions": list(
                dict.fromkeys(conditions + ["received_gains_not_exclusive_combat", "weekly_exclusion_not_proven"])
            ),
            "reason_codes": rate_reasons,
        },
        "selection": {
            "group_indexes": [selected["index"]] if selected else [],
            "passage_ids": passage_ids,
            "criterion": "calculable_known_context_cycle_recency_duration",
            "comparison": comparison,
            "alternatives": [
                {
                    "group_index": entry["index"],
                    "value": entry["value"],
                    "complete_count": entry["group"].get("complete_count"),
                    "partial_count": entry["group"].get("partial_count"),
                    "zero_reward_count": entry["group"].get("zero_reward_count"),
                    "payment_unknown_count": entry["group"].get("payment_unknown_count"),
                    "duration_seconds": _number(entry["group"].get("duration_seconds")),
                    "passage_ids": list(entry["group"].get("passage_ids") or []),
                    "context": {field: deepcopy(entry["group"].get(field)) for field in _LOCAL_CONTEXT_FIELDS},
                    "build_signatures": deepcopy(entry["group"].get("build_signatures") or []),
                    "last_at": entry["group"].get("last_at"),
                    "first_at": entry["group"].get("first_at"),
                    "comparison": entry["comparison"],
                    "reason_codes": entry["value_reasons"],
                    "omission_reason": "lower_selection_priority",
                }
                for entry in candidates[1:]
            ],
        },
        "sample": sample,
        "merits": merits,
        "equipment": {
            "profile_event_ids": profile_ids,
            "historical_profiles": historical_profiles,
            "current_profile": current_profile,
            "dps_scaling_applied": False,
        },
        "provenance": {
            "method_version": data.get("method_version"),
            "range_start": data.get("start"),
            "range_end": data.get("end"),
            "passage_ids": passage_ids,
            "complete_passage_ids": sorted(complete_ids),
            "start_event_ids": [passage.get("start_event_id") for passage in passages],
            "end_event_ids": [passage.get("end_event_id") for passage in passages],
            "events": source_events,
            "site_context": {field: deepcopy(site.get(field)) for field in _LOCAL_SITE_FIELDS},
        },
        "quality": quality,
    }
