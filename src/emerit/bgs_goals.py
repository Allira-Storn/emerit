# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Immutable local BGS goals, bounded storage and evidence-based advice.

This module receives public facts and a rulebook. It performs no I/O, changes no
language and carries no player position or contribution data. Codes and rule IDs
are rendered by the presentation owner, with explicit interface and terms languages.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from emerit.bgs import faction_key

if TYPE_CHECKING:
    from emerit.rules import BgsGoalActionRule, BgsGoalRules, StateKnowledge

MODES = (
    "avoid_conflict",
    "prepare_conflict",
    "favor_state",
    "resolve_state",
    "observe_state",
    "maintain_influence",
)
DOCUMENT_VERSION = 1
MAX_DOCUMENT_BYTES = 64 * 1024
MAX_ENTRIES = 64
MAX_NAME_BYTES = 512
MAX_KEY_BYTES = 64
MAX_SQLITE_INTEGER = (1 << 63) - 1


class GoalDataError(ValueError):
    """Invalid local data, never equivalent to an absent goal document."""

    def __init__(self, code: str, *, faction: str | None = None) -> None:
        self.code = code
        self.faction = faction
        super().__init__(code)


def _tuples(owner: Any, *names: str) -> None:
    for name in names:
        object.__setattr__(owner, name, tuple(getattr(owner, name)))


@dataclass(frozen=True, slots=True)
class Goal:
    system_address: int
    faction: str
    mode: str
    state_key: str | None = None
    opponent: str | None = None
    preferred_conflict_type: str | None = None
    influence_bounds: tuple[float, float] | None = None

    def __post_init__(self) -> None:
        if self.influence_bounds is not None:
            _tuples(self, "influence_bounds")


@dataclass(frozen=True, slots=True)
class GoalEntry:
    faction: str
    revision: int
    chosen_at: str
    goal: Goal | None


@dataclass(frozen=True, slots=True)
class GoalDocument:
    system_address: int
    revision: int = 0
    selected_faction: str | None = None
    entries: tuple[GoalEntry, ...] = ()
    version: int = DOCUMENT_VERSION

    def __post_init__(self) -> None:
        _tuples(self, "entries")

    def entry(self, faction: str) -> GoalEntry | None:
        return next((entry for entry in self.entries if entry.faction == faction), None)


@dataclass(frozen=True, slots=True)
class Evidence:
    id: str
    source: str | None = None
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    quality: str = "missing"
    reason_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _tuples(self, "reason_codes")


@dataclass(frozen=True, slots=True)
class FactionFacts:
    name: str
    influence: float | None = None
    state: str | None = None
    active: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    recovering: tuple[str, ...] = ()
    controlling: bool | None = None
    government: str | None = None
    allegiance: str | None = None
    influence_evidence: Evidence | None = None
    states_evidence: Evidence | None = None
    government_evidence: Evidence | None = None
    control_evidence: Evidence | None = None
    allegiance_evidence: Evidence | None = None

    def __post_init__(self) -> None:
        _tuples(self, "active", "pending", "recovering")


@dataclass(frozen=True, slots=True)
class ConflictFacts:
    faction1: str
    faction2: str
    war_type: str | None = None
    status: str | None = None
    stake1: str | None = None
    stake2: str | None = None
    won_days1: int | None = None
    won_days2: int | None = None
    evidence: Evidence | None = None
    current: bool = False


@dataclass(frozen=True, slots=True)
class LocationFacts:
    id: str
    name: str
    body: str | None = None
    owner: str | None = None
    services: tuple[str, ...] = ()
    owner_evidence: Evidence | None = None
    services_evidence: Evidence | None = None
    demand: tuple[str, ...] = ()
    legal: tuple[str, ...] = ()
    profitable: tuple[str, ...] = ()
    market_evidence: Evidence | None = None

    def __post_init__(self) -> None:
        _tuples(self, "services", "demand", "legal", "profitable")


@dataclass(frozen=True, slots=True)
class BgsFacts:
    system_address: int
    system_name: str
    controlling_faction: str | None = None
    factions: tuple[FactionFacts, ...] = ()
    conflicts: tuple[ConflictFacts, ...] = ()
    locations: tuple[LocationFacts, ...] = ()
    missing: tuple[str, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    facts_stamp: str = ""

    def __post_init__(self) -> None:
        _tuples(self, "factions", "conflicts", "locations", "missing", "evidence")

    def faction(self, name: str) -> FactionFacts | None:
        return next((faction for faction in self.factions if faction.name == name), None)


@dataclass(frozen=True, slots=True)
class Condition:
    code: str
    status: str
    claim_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    faction: str | None = None
    opponent: str | None = None
    state_key: str | None = None
    value: float | str | None = None

    def __post_init__(self) -> None:
        _tuples(self, "claim_ids", "evidence_ids")


@dataclass(frozen=True, slots=True)
class Action:
    rule_id: str
    status: str
    beneficiary: str | None = None
    victim: str | None = None
    location_id: str | None = None
    direction: int = 0
    conditions: tuple[Condition, ...] = ()
    claim_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    warning_ids: tuple[str, ...] = ()
    message_id: str = ""

    def __post_init__(self) -> None:
        _tuples(self, "conditions", "claim_ids", "evidence_ids", "warning_ids")


@dataclass(frozen=True, slots=True)
class Advice:
    entry: GoalEntry
    status: str
    reason_code: str
    conditions: tuple[Condition, ...] = ()
    actions: tuple[Action, ...] = ()
    warning_ids: tuple[str, ...] = ()
    facts_stamp: str = ""
    rules_stamp: str = ""
    calculated_at: str = ""

    def __post_init__(self) -> None:
        _tuples(self, "conditions", "actions", "warning_ids")


@dataclass(frozen=True, slots=True)
class RequestContext:
    system_address: int
    faction: str
    pair_revision: int = 0
    document_revision: int = 0
    selected_faction: str | None = None
    navigation_seq: int = 0
    request_seq: int = 0
    facts_generation: int = 0
    lang: str = "fr"
    terms_code: str = "fr"


@dataclass(frozen=True, slots=True)
class GoalContext:
    system_address: int
    document: GoalDocument
    facts: BgsFacts | None
    catalogue: tuple[StateKnowledge, ...] = ()
    advice: Advice | None = None
    context: RequestContext | None = None

    def __post_init__(self) -> None:
        _tuples(self, "catalogue")


@dataclass(frozen=True, slots=True)
class GoalWriteReceipt:
    request_id: str
    system_address: int
    faction: str
    expected_pair_revision: int
    pair_revision: int
    changed: bool
    document: GoalDocument
    goal_changed: bool = False
    selection_changed: bool = False


BgsGoalWriteReceipt = GoalWriteReceipt


def _integer(value: Any, code: str, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= MAX_SQLITE_INTEGER:
        raise GoalDataError(code)
    return value


def _text(value: Any, code: str, *, limit: int = MAX_NAME_BYTES) -> str:
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
        raise GoalDataError(code)
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise GoalDataError(code) from exc
    if size > limit:
        raise GoalDataError(code)
    return value


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else None


def _fraction(value: Any, code: str) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value):
        raise GoalDataError(code)
    return float(value)


def _check_goal(goal: Goal) -> None:
    if not isinstance(goal, Goal):
        raise GoalDataError("goal_type")
    _integer(goal.system_address, "system_address", minimum=1)
    _text(goal.faction, "faction")
    if not faction_key(goal.faction):
        raise GoalDataError("faction", faction=goal.faction)
    if goal.mode not in MODES:
        raise GoalDataError("mode", faction=goal.faction)
    for value, code, limit in (
        (goal.state_key, "state_key", MAX_KEY_BYTES),
        (goal.opponent, "opponent", MAX_NAME_BYTES),
        (goal.preferred_conflict_type, "preferred_conflict_type", MAX_KEY_BYTES),
    ):
        if value is not None:
            _text(value, code, limit=limit)
    state_mode = goal.mode in ("favor_state", "resolve_state", "observe_state")
    if state_mode != (goal.state_key is not None):
        raise GoalDataError("state_for_mode", faction=goal.faction)
    if goal.opponent is not None and goal.mode not in ("avoid_conflict", "prepare_conflict"):
        raise GoalDataError("opponent_for_mode", faction=goal.faction)
    if goal.mode == "prepare_conflict" and goal.opponent is None:
        raise GoalDataError("opponent_required", faction=goal.faction)
    if goal.preferred_conflict_type is not None and goal.mode != "prepare_conflict":
        raise GoalDataError("preference_for_mode", faction=goal.faction)
    if (goal.influence_bounds is not None) != (goal.mode == "maintain_influence"):
        raise GoalDataError("bounds_for_mode", faction=goal.faction)
    if goal.influence_bounds is not None:
        if len(goal.influence_bounds) != 2:
            raise GoalDataError("bounds", faction=goal.faction)
        low, high = (_fraction(value, "bounds") for value in goal.influence_bounds)
        if low > high:
            raise GoalDataError("bounds_order", faction=goal.faction)


def _fields(value: Any, allowed: set[str], required: set[str], code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - allowed:
        raise GoalDataError(code)
    return value


def _goal_from_data(value: Any) -> Goal:
    data = _fields(
        value,
        {"system_address", "faction", "mode", "state_key", "opponent", "preferred_conflict_type", "influence_bounds"},
        {"system_address", "faction", "mode"},
        "goal_fields",
    )
    bounds = data.get("influence_bounds")
    if bounds is not None and not isinstance(bounds, list):
        raise GoalDataError("bounds_type")
    goal = Goal(**data)
    _check_goal(goal)
    return goal


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GoalDataError("duplicate_json_key")
        result[key] = value
    return result


def _constant(_value: str) -> None:
    raise GoalDataError("nonfinite_json_number")


def parse_document(text: str | None, *, system_address: int) -> GoalDocument:
    """Decode a closed version-one document; only absent metadata yields an empty one."""
    _integer(system_address, "system_address", minimum=1)
    if text is None:
        return GoalDocument(system_address)
    if not isinstance(text, str):
        raise GoalDataError("document_type")
    try:
        if len(text.encode("utf-8")) > MAX_DOCUMENT_BYTES:
            raise GoalDataError("document_size")
        raw = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_constant)
    except GoalDataError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise GoalDataError("invalid_json") from exc
    data = _fields(
        raw,
        {"version", "system_address", "revision", "selected_faction", "entries"},
        {"version", "system_address", "revision", "selected_faction", "entries"},
        "document_fields",
    )
    if type(data["version"]) is not int or data["version"] != DOCUMENT_VERSION:
        raise GoalDataError("document_version")
    address = _integer(data["system_address"], "system_address", minimum=1)
    if address != system_address:
        raise GoalDataError("address_mismatch")
    revision = _integer(data["revision"], "document_revision")
    selected = data["selected_faction"]
    if selected is not None:
        _text(selected, "selected_faction")
    records = data["entries"]
    if not isinstance(records, list) or len(records) > MAX_ENTRIES:
        raise GoalDataError("entries_size")
    entries: list[GoalEntry] = []
    seen: set[str] = set()
    for record in records:
        fields = _fields(
            record,
            {"faction", "revision", "chosen_at", "goal"},
            {"faction", "revision", "chosen_at", "goal"},
            "entry_fields",
        )
        faction = _text(fields["faction"], "faction")
        folded = faction_key(faction)
        if not folded or folded in seen:
            raise GoalDataError("ambiguous_faction", faction=faction)
        seen.add(folded)
        pair_revision = _integer(fields["revision"], "pair_revision", minimum=1)
        if pair_revision > revision:
            raise GoalDataError("revision_order", faction=faction)
        chosen_at = _text(fields["chosen_at"], "chosen_at", limit=128)
        if _timestamp(chosen_at) is None:
            raise GoalDataError("chosen_at", faction=faction)
        goal = _goal_from_data(fields["goal"]) if fields["goal"] is not None else None
        if goal is not None and (goal.system_address != address or goal.faction != faction):
            raise GoalDataError("entry_identity", faction=faction)
        entries.append(GoalEntry(faction, pair_revision, chosen_at, goal))
    if selected is not None and not any(entry.faction == selected for entry in entries):
        raise GoalDataError("selected_missing", faction=selected)
    if not entries and (revision != 0 or selected is not None):
        raise GoalDataError("empty_revision")
    return GoalDocument(address, revision, selected, tuple(entries), DOCUMENT_VERSION)


def dump_document(document: GoalDocument) -> str:
    """Encode and revalidate the same bounded schema used on every read."""
    if not isinstance(document, GoalDocument):
        raise GoalDataError("document_type")
    try:
        encoded = json.dumps(asdict(document), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise GoalDataError("document_encoding") from exc
    parse_document(encoded, system_address=document.system_address)
    return encoded


def catalogue(
    rules: BgsGoalRules, registered_state_keys: Iterable[str], raw_states: Iterable[str] = ()
) -> tuple[StateKnowledge, ...]:
    """Join supplied registry, observations and rulebook without inventing capabilities."""
    from emerit.rules import StateKnowledge

    keys = set(registered_state_keys) | set(raw_states) | {state.key for state in rules.states}
    return tuple(
        rules.state(key) or StateKnowledge(key, "insufficient", "unknown", False, False, 0, (), (), ("unknown_state",))
        for key in sorted(keys, key=lambda item: (item.casefold(), item))
    )


def _influence(faction: FactionFacts | None) -> float | None:
    value = faction.influence if faction is not None else None
    return float(value) if type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value) else None


def _ids(*evidence: Evidence | None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(item.id for item in evidence if item is not None))


def _knowledge(rules: BgsGoalRules, key: str | None) -> StateKnowledge | None:
    if key is None:
        return None
    return rules.state(key) or next((state for state in rules.states if state.key.casefold() == key.casefold()), None)


def _state_phase(faction: FactionFacts, key: str) -> str:
    if key in faction.active:
        return "active"
    if key in faction.pending:
        return "pending"
    if key in faction.recovering:
        return "recovering"
    if key == faction.state:
        return "unknown"
    return "absent"


def validate_goal(goal: Goal, facts: BgsFacts, rules: BgsGoalRules) -> tuple[Condition, ...]:
    """Separate structural storage validity from the observed feasibility of a goal."""
    _check_goal(goal)
    faction = facts.faction(goal.faction)
    conditions = [
        Condition("system_identity", "met" if facts.system_address == goal.system_address else "unmet"),
        Condition("faction_present", "met" if faction is not None else "unmet", faction=goal.faction),
        Condition("mode_supported", "met" if goal.mode in rules.modes else "unmet"),
    ]
    if goal.opponent is not None:
        conditions.append(
            Condition(
                "opponent_present",
                "met" if goal.opponent != goal.faction and facts.faction(goal.opponent) else "unmet",
                faction=goal.faction,
                opponent=goal.opponent,
            )
        )
    if goal.preferred_conflict_type is not None:
        conditions.append(
            Condition(
                "conflict_preference_known",
                "met" if rules.conflict_state(goal.preferred_conflict_type) else "unmet",
                value=goal.preferred_conflict_type,
            )
        )
    if goal.state_key is not None:
        knowledge = _knowledge(rules, goal.state_key)
        allowed = goal.mode == "observe_state" or (
            knowledge is not None and (knowledge.favor if goal.mode == "favor_state" else knowledge.resolve)
        )
        conditions.append(
            Condition(
                "state_capability",
                "met" if allowed else "unmet",
                state_key=goal.state_key,
                claim_ids=knowledge.claim_ids if knowledge else (),
            )
        )
        if goal.mode == "resolve_state" and faction is not None:
            phase = _state_phase(faction, goal.state_key)
            current = phase in ("active", "pending")
            if knowledge is not None and knowledge.dimension == "conflict":
                current = phase == "active"
            conditions.append(
                Condition(
                    "state_current",
                    "met" if current else "unknown" if phase == "unknown" else "unmet",
                    state_key=goal.state_key,
                    evidence_ids=_ids(faction.states_evidence),
                    value=phase,
                )
            )
    return tuple(conditions)


def _fresh(evidence: Evidence | None, rules: BgsGoalRules, now: datetime) -> str:
    if evidence is None or evidence.quality not in ("observation", "observed") or not evidence.source:
        return "unknown"
    at = _timestamp(evidence.last_seen_at)
    if at is None or rules.stale_hours is None:
        return "unknown"
    age = (now - at).total_seconds() / 3600
    return "met" if 0 <= age <= rules.stale_hours else "unknown"


def _proof_condition(evidence: Evidence | None, rules: BgsGoalRules, now: datetime, code: str) -> Condition:
    return Condition(code, _fresh(evidence, rules, now), evidence_ids=_ids(evidence))


def validate_goal_structure(goal: Goal) -> None:
    """Validate only the bounded shape; missing public facts do not invalidate storage."""
    _check_goal(goal)


def _conflict_state(rules: BgsGoalRules, conflict: ConflictFacts) -> StateKnowledge | None:
    return rules.conflict_state(conflict.war_type) if conflict.war_type is not None else None


def _current_conflict(conflict: ConflictFacts, facts: BgsFacts, rules: BgsGoalRules, now: datetime) -> bool:
    state = _conflict_state(rules, conflict)
    if not conflict.current or state is None or conflict.status not in ("active", "pending", "recovering"):
        return False
    if _fresh(conflict.evidence, rules, now) != "met":
        return False
    for name in (conflict.faction1, conflict.faction2):
        faction = facts.faction(name)
        if faction is None or _fresh(faction.states_evidence, rules, now) != "met":
            return False
        if _state_phase(faction, state.key) != conflict.status:
            return False
    return True


def _conflicts(facts: BgsFacts, faction: str, rules: BgsGoalRules, now: datetime) -> tuple[ConflictFacts, ...]:
    priority = {"active": 0, "pending": 1, "recovering": 2}
    return tuple(
        sorted(
            (conflict for conflict in facts.conflicts if faction in (conflict.faction1, conflict.faction2)),
            key=lambda conflict: (
                0 if _current_conflict(conflict, facts, rules, now) else 1,
                priority.get(conflict.status or "", 3),
                conflict.faction1,
                conflict.faction2,
                conflict.war_type or "",
                conflict.evidence.id if conflict.evidence else "",
            ),
        )
    )


def _not_frozen(faction: FactionFacts, facts: BgsFacts, rules: BgsGoalRules, now: datetime) -> str:
    if any(
        _current_conflict(conflict, facts, rules, now) and conflict.status == "active"
        for conflict in _conflicts(facts, faction.name, rules, now)
    ):
        return "unmet"
    if _fresh(faction.states_evidence, rules, now) != "met":
        return "unknown"
    states = (*faction.active, *((faction.state,) if faction.state else ()))
    conflict_phases = tuple(
        _state_phase(faction, key)
        for key in states
        if (state := rules.state(key)) is not None and state.dimension == "conflict"
    )
    if "active" in conflict_phases:
        return "unmet"
    return "unknown" if "unknown" in conflict_phases else "met"


def _pairs(faction: FactionFacts, facts: BgsFacts, rules: BgsGoalRules, now: datetime) -> tuple[Condition, ...]:
    """Retain every exact pair and use unrounded values; policy margins are not triggers."""
    conditions: list[Condition] = []
    mine = _influence(faction)
    floor = rules.claim("BGO-R02")
    for rival in sorted(facts.factions, key=lambda item: item.name):
        if rival.name == faction.name:
            continue
        theirs = _influence(rival)
        proofs = _ids(faction.influence_evidence, rival.influence_evidence)
        fresh = all(
            _fresh(proof, rules, now) == "met" for proof in (faction.influence_evidence, rival.influence_evidence)
        )
        gap = abs(mine - theirs) if mine is not None and theirs is not None else None
        status = "met" if gap is not None and fresh else "unknown"
        conditions.append(Condition("pair_gap", status, ("BGO-R01",), proofs, faction.name, rival.name, value=gap))
        if rules.warning_margin is not None:
            near = "unknown" if gap is None or not fresh else ("met" if gap <= rules.warning_margin else "unmet")
            conditions.append(
                Condition(
                    "policy_pair_near",
                    near,
                    evidence_ids=proofs,
                    faction=faction.name,
                    opponent=rival.name,
                    value=rules.warning_margin,
                )
            )
        if floor is not None and type(floor.value) in (int, float) and math.isfinite(floor.value):
            for member, influence in ((faction, mine), (rival, theirs)):
                # A community floor describes each faction, never their gap. The
                # exact boundary remains unknown unless the sourced claim confirms it.
                eligible = "unknown"
                if influence is not None and fresh:
                    if influence > floor.value:
                        eligible = "met"
                    elif influence < floor.value:
                        eligible = "unmet"
                    elif floor.confirmed:
                        eligible = "met"
                conditions.append(
                    Condition(
                        "community_floor",
                        eligible,
                        (floor.id,),
                        _ids(member.influence_evidence),
                        member.name,
                        rival.name if member is faction else faction.name,
                        value=influence,
                    )
                )
        conditions.append(
            Condition(
                "type_to_confirm",
                "unknown",
                ("BGO-R03",),
                _ids(faction.government_evidence, rival.government_evidence),
                faction.name,
                rival.name,
            )
        )
    return tuple(conditions)


def _location(
    rule: BgsGoalActionRule, faction: str, facts: BgsFacts, rules: BgsGoalRules, now: datetime
) -> LocationFacts | None:
    services = tuple(
        requirement.split(":", 1)[1] for requirement in rule.requires if requirement.startswith("service:")
    )
    if not services:
        return None
    return next(
        (
            location
            for location in sorted(facts.locations, key=lambda item: (item.name, item.id))
            if location.owner == faction
            and _fresh(location.owner_evidence, rules, now) == "met"
            and _fresh(location.services_evidence, rules, now) == "met"
            and all(service in location.services for service in services)
        ),
        None,
    )


def _action(
    action_id: str,
    goal: Goal,
    faction: FactionFacts,
    facts: BgsFacts,
    rules: BgsGoalRules,
    now: datetime,
    *,
    beneficiary: str | None = None,
    victim: str | None = None,
    conflict: ConflictFacts | None = None,
    negative: bool = False,
) -> Action | None:
    rule = rules.action(action_id)
    if rule is None:
        return None
    target = beneficiary or faction.name
    location = _location(rule, target, facts, rules, now)
    conditions: list[Condition] = []
    for requirement in rule.requires:
        status = "unknown"
        proof: tuple[str, ...] = ()
        value: str | None = None
        if requirement == "explicit_negative_goal":
            status = "met" if negative else "unmet"
        elif requirement == "influence_not_frozen":
            target_faction = facts.faction(target)
            status = _not_frozen(target_faction, facts, rules, now) if target_faction else "unknown"
            proof = _ids(target_faction.states_evidence if target_faction else None)
        elif requirement == "state_active_or_pending":
            phase = _state_phase(faction, goal.state_key) if goal.state_key else "absent"
            status = "met" if phase in ("active", "pending") else "unmet"
            if status == "met" and _fresh(faction.states_evidence, rules, now) != "met":
                status = "unknown"
            proof = _ids(faction.states_evidence)
            value = phase
        elif requirement in ("active_received_war", "active_received_election", "conflict_camp"):
            state = _conflict_state(rules, conflict) if conflict is not None else None
            received = conflict is not None and _current_conflict(conflict, facts, rules, now)
            right_action = state is not None and action_id in state.action_ids
            status = "met" if received and conflict.status == "active" and right_action else "unmet"
            proof = _ids(conflict.evidence if conflict else None, faction.states_evidence)
        elif requirement == "station_owner" and location is not None:
            status, proof = "met", _ids(location.owner_evidence)
        elif requirement in ("market_service", "receiving_service") and location is not None:
            status, proof = "met", _ids(location.services_evidence)
        elif requirement.startswith("service:") and location is not None:
            service = requirement.split(":", 1)[1]
            status = "met" if service in location.services else "unmet"
            proof, value = _ids(location.services_evidence), service
        elif requirement.startswith("commodity:"):
            value = requirement.split(":", 1)[1]
            if location is not None and _fresh(location.market_evidence, rules, now) == "met":
                status = "met" if value in location.demand else "unmet"
                proof = _ids(location.market_evidence)
        elif requirement in ("commodity_legality", "commodity_demand", "sale_profit") and location is not None:
            # A generic sale has no received commodity identity in this model.
            # A market timestamp alone cannot prove an appropriate profitable sale.
            proof = _ids(location.market_evidence)
        elif requirement == "affected_destination" and location is not None:
            proof = _ids(location.owner_evidence, faction.states_evidence)
        elif requirement == "victim_asset_owner":
            # Jurisdiction, a Powerplay agent and a contact owner are not a victim.
            proof = _ids(faction.control_evidence)
        elif requirement == "government_effect":
            proof = _ids(faction.government_evidence)
        conditions.append(
            Condition(requirement, status, rule.claim_ids, proof, target, goal.opponent, goal.state_key, value)
        )
    if any(condition.status == "unmet" for condition in conditions):
        return None
    status = "conditional" if any(condition.status == "unknown" for condition in conditions) else "ready"
    if rule.beneficiary_role:
        beneficiary = target if rule.beneficiary_role != "negative_beneficiary" else beneficiary
    else:
        beneficiary = None
    if not rule.victim_role:
        victim = None
    evidence_ids = tuple(dict.fromkeys(proof for condition in conditions for proof in condition.evidence_ids))
    return Action(
        rule.id,
        status,
        beneficiary,
        victim,
        location.id if location else None,
        rule.direction,
        tuple(conditions),
        rule.claim_ids,
        evidence_ids,
        rule.warning_ids,
        rule.message_id,
    )


def _support(
    target: FactionFacts, goal: Goal, facts: BgsFacts, rules: BgsGoalRules, now: datetime
) -> tuple[Action, ...]:
    if _not_frozen(target, facts, rules, now) == "unmet":
        return ()
    return tuple(
        action
        for action_id in ("BGO-A13", "BGO-A01", "BGO-A02", "BGO-A03")
        if (action := _action(action_id, goal, target, facts, rules, now, beneficiary=target.name)) is not None
    )


def advise(facts: BgsFacts, entry: GoalEntry, rules: BgsGoalRules, *, now: datetime) -> Advice:
    """Produce deterministic advice with observed phases ahead of any intended direction."""
    if now.tzinfo is None:
        raise ValueError("now_requires_timezone")
    now = now.astimezone(UTC)
    calculated_at = now.isoformat()
    goal = entry.goal
    if goal is None:
        return Advice(
            entry,
            "removed",
            "goal_removed",
            facts_stamp=facts.facts_stamp,
            rules_stamp=rules.stamp,
            calculated_at=calculated_at,
        )
    if goal.faction != entry.faction:
        raise GoalDataError("entry_identity", faction=entry.faction)
    conditions = list(validate_goal(goal, facts, rules))
    unmet = next((condition for condition in conditions if condition.status == "unmet"), None)
    if unmet is not None:
        warning_ids = ("BGO-M12",) if unmet.code == "state_capability" else ()
        if unmet.code == "state_current" and unmet.value in ("recovering", "absent"):
            warning_ids = ("BGO-M14",)
        return Advice(
            entry,
            "unavailable",
            unmet.code,
            tuple(conditions),
            warning_ids=warning_ids,
            facts_stamp=facts.facts_stamp,
            rules_stamp=rules.stamp,
            calculated_at=calculated_at,
        )
    faction = facts.faction(goal.faction)
    assert faction is not None
    warnings: list[str] = []
    actions: list[Action] = []
    influence_mode = goal.mode in ("avoid_conflict", "prepare_conflict", "maintain_influence")
    proof = faction.influence_evidence if influence_mode else faction.states_evidence
    conditions.append(_proof_condition(proof, rules, now, "goal_evidence"))
    for missing in facts.missing:
        conditions.append(Condition("missing_evidence", "unknown", value=missing))
    for phase, states in (("active", faction.active), ("pending", faction.pending), ("recovering", faction.recovering)):
        for key in states:
            conditions.append(
                Condition(
                    "observed_state",
                    "met",
                    evidence_ids=_ids(faction.states_evidence),
                    faction=faction.name,
                    state_key=key,
                    value=phase,
                )
            )
    pairs = _pairs(faction, facts, rules, now)
    conditions.extend(pairs)
    if any(condition.code == "policy_pair_near" and condition.status == "met" for condition in pairs):
        warnings.append("BGO-M09")
    conflicts = _conflicts(facts, faction.name, rules, now)
    current = tuple(conflict for conflict in conflicts if _current_conflict(conflict, facts, rules, now))
    for conflict in conflicts:
        other = conflict.faction2 if conflict.faction1 == faction.name else conflict.faction1
        is_current = conflict in current
        conditions.append(
            Condition(
                "received_conflict",
                "met" if is_current else "unknown",
                ("BGO-R03",),
                _ids(conflict.evidence),
                faction.name,
                other,
                value=conflict.war_type,
            )
        )
        conditions.append(
            Condition(
                "conflict_phase",
                "met" if is_current else "unknown",
                ("BGO-R06",),
                _ids(conflict.evidence),
                faction.name,
                other,
                value=conflict.status if is_current else "historical",
            )
        )
        warnings.append("BGO-M04" if is_current else "BGO-M14")
        if goal.preferred_conflict_type is not None and conflict.war_type != goal.preferred_conflict_type:
            conditions.append(
                Condition(
                    "conflict_preference_mismatch",
                    "met",
                    ("BGO-R03",),
                    _ids(conflict.evidence),
                    faction.name,
                    other,
                    value=conflict.war_type,
                )
            )
    active = tuple(conflict for conflict in current if conflict.status == "active")
    frozen = _not_frozen(faction, facts, rules, now)
    conditions.append(
        Condition("influence_not_frozen", frozen, ("BGO-R06",), _ids(faction.states_evidence), faction.name)
    )
    status, reason = "conditional", "directional_goal"
    if influence_mode:
        warnings.extend(("BGO-M02", "BGO-M03", "BGO-M09"))
        if frozen == "unmet":
            status, reason = "blocked", "current_conflict"
            if goal.mode == "avoid_conflict":
                warnings.append("BGO-M05")
        elif _influence(faction) is None:
            reason = "influence_unknown"
        elif goal.mode == "maintain_influence":
            assert goal.influence_bounds is not None
            low, high = goal.influence_bounds
            influence = _influence(faction)
            assert influence is not None
            conditions.append(Condition("influence_policy", "met", faction=faction.name, value=influence))
            if influence < low:
                actions.extend(_support(faction, goal, facts, rules, now))
                reason = "influence_below_range"
            elif influence > high:
                reason = "stop_faction_support"
                conditions.append(Condition("stop_faction_support", "met", faction=faction.name))
                # Supporting alternatives can threaten their other pairs. Offer a
                # verification route, without silently choosing another beneficiary.
            else:
                status, reason = "observation", "influence_in_range"
        else:
            reason = "prepare_pair" if goal.mode == "prepare_conflict" else "avoid_pairs"
            rivals = tuple(
                rival
                for rival in facts.factions
                if rival.name != faction.name and (goal.opponent is None or rival.name == goal.opponent)
            )
            mine = _influence(faction)
            directions = tuple(
                faction.name if mine > theirs else rival.name
                for rival in rivals
                if (theirs := _influence(rival)) is not None and mine is not None and mine != theirs
            )
            choice_required = goal.mode == "avoid_conflict" and goal.opponent is None and len(set(directions)) > 1
            if choice_required:
                reason = "choice_required"
                conditions.append(Condition("strategy_choice", "unknown", faction=faction.name))
            for rival in sorted(rivals, key=lambda item: item.name):
                if choice_required:
                    continue
                mine, theirs = _influence(faction), _influence(rival)
                if mine is None or theirs is None:
                    continue
                if mine == theirs:
                    conditions.append(
                        Condition(
                            "meeting_unconfirmed",
                            "unknown",
                            ("BGO-R01",),
                            _ids(faction.influence_evidence, rival.influence_evidence),
                            faction.name,
                            rival.name,
                            value=0.0,
                        )
                    )
                    continue
                support_mine = (mine < theirs) if goal.mode == "prepare_conflict" else (mine > theirs)
                support = faction if support_mine else rival
                candidate_actions = _support(support, goal, facts, rules, now)
                for action in candidate_actions:
                    if action not in actions:
                        actions.append(action)
                if not support_mine:
                    for condition in _pairs(support, facts, rules, now):
                        if condition not in conditions:
                            conditions.append(condition)
                    conditions.append(
                        Condition(
                            "alternative_pair_countereffects", "unknown", faction=support.name, opponent=faction.name
                        )
                    )
                    negative = _action("BGO-A12", goal, faction, facts, rules, now, victim=faction.name, negative=True)
                    if negative is not None and negative not in actions:
                        actions.append(negative)
    elif goal.mode == "observe_state":
        status, reason = "observation", "observe_state"
        state = _knowledge(rules, goal.state_key)
        if state is None or state.knowledge == "insufficient":
            warnings.append("BGO-M12")
        if goal.state_key and _state_phase(faction, goal.state_key) == "recovering":
            warnings.append("BGO-M14")
    else:
        state = _knowledge(rules, goal.state_key)
        assert state is not None
        warnings.extend(state.reason_ids)
        warnings.append("BGO-M06")
        if state.dimension == "economy":
            warnings.append("BGO-M07")
        if (
            state.dimension == "movement"
            and goal.state_key
            and _state_phase(faction, goal.state_key) in ("active", "pending")
        ):
            warnings.append("BGO-M08")
        if goal.mode == "resolve_state" and goal.state_key and _state_phase(faction, goal.state_key) == "unknown":
            status, reason = "unavailable", "state_phase_unknown"
        elif state.dimension == "conflict":
            reason = "received_conflict"
            for conflict in active:
                received_state = _conflict_state(rules, conflict)
                if received_state is None or received_state.key != goal.state_key:
                    continue
                other = conflict.faction2 if conflict.faction1 == faction.name else conflict.faction1
                for action_id in received_state.action_ids:
                    action = _action(
                        action_id,
                        goal,
                        faction,
                        facts,
                        rules,
                        now,
                        beneficiary=faction.name,
                        victim=other,
                        conflict=conflict,
                    )
                    if action is not None:
                        actions.append(action)
            if not active:
                status, reason = "unavailable", "conflict_not_current"
        elif goal.mode == "resolve_state" and state.knowledge == "insufficient":
            status, reason = "unavailable", "observed_response_missing"
            conditions.append(
                Condition(
                    "missing_response_effect",
                    "unknown",
                    state.claim_ids,
                    faction=faction.name,
                    state_key=goal.state_key,
                )
            )
        else:
            direction = state.favor_direction if goal.mode == "favor_state" else 1
            for action_id in state.action_ids:
                rule = rules.action(action_id)
                if rule is None or rule.direction != direction or rule.dimension in ("conflict", "observation"):
                    continue
                if rule.dimension == "influence" and frozen == "unmet":
                    continue
                action = _action(
                    action_id,
                    goal,
                    faction,
                    facts,
                    rules,
                    now,
                    beneficiary=faction.name if direction > 0 else None,
                    victim=faction.name if direction < 0 else None,
                    negative=direction < 0,
                )
                if action is not None:
                    actions.append(action)
            if (
                goal.mode == "favor_state"
                and state.continued_support_state is not None
                and goal.state_key
                and _state_phase(faction, goal.state_key) == "active"
            ):
                conditions.append(
                    Condition(
                        "continued_support_state",
                        "unknown",
                        state.claim_ids,
                        _ids(faction.states_evidence),
                        faction=faction.name,
                        state_key=state.continued_support_state,
                    )
                )
    observation = _action("BGO-A14", goal, faction, facts, rules, now)
    if observation is not None:
        actions.append(observation)
    if any(
        condition.status == "unknown" and condition.code in ("goal_evidence", "missing_evidence")
        for condition in conditions
    ):
        warnings.append("BGO-M13")
        # Complete rules and a current type cannot rejuvenate incomplete facts.
        if status == "ready":
            status = "conditional"
    if status == "conditional" and actions and all(action.status == "ready" for action in actions):
        if all(condition.status != "unknown" for condition in conditions):
            status = "ready"
    return Advice(
        entry,
        status,
        reason,
        tuple(conditions),
        tuple(actions),
        tuple(dict.fromkeys(warnings)),
        facts.facts_stamp,
        rules.stamp,
        calculated_at,
    )
