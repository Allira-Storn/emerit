# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded local documents and adversarial, wholly synthetic BGS situations."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit.bgs_goals import (
    MAX_DOCUMENT_BYTES,
    MAX_ENTRIES,
    MAX_SQLITE_INTEGER,
    Action,
    Advice,
    BgsFacts,
    ConflictFacts,
    Evidence,
    FactionFacts,
    Goal,
    GoalDataError,
    GoalDocument,
    GoalEntry,
    LocationFacts,
    advise,
    catalogue,
    dump_document,
    parse_document,
    validate_goal,
    validate_goal_structure,
)
from emerit.rules import load_rules, parse_rules

NOW = datetime(2026, 10, 12, 12, tzinfo=UTC)
AT = NOW.isoformat()
ADDRESS = 9_000_000_000
CHOSEN = "Secondary Faction"
OTHER = "Controlling Faction"


@pytest.fixture
def book():
    # Embedded public rule data only: no configuration, settings, SQLite or journals.
    return load_rules().bgs_goals


def _proof(identity: str, *, quality: str = "observation", age: float = 1) -> Evidence:
    observed = (NOW - timedelta(hours=age)).isoformat()
    return Evidence(identity, "synthetic", observed, observed, quality)


def _faction(name=CHOSEN, influence=0.3, *, active=(), pending=(), recovering=(), government=None):
    return FactionFacts(
        name,
        influence,
        active=active,
        pending=pending,
        recovering=recovering,
        government=government,
        influence_evidence=_proof(name + ":influence"),
        states_evidence=_proof(name + ":states"),
        government_evidence=_proof(name + ":government", quality="retained"),
    )


def _facts(*factions, conflicts=(), locations=()):
    return BgsFacts(ADDRESS, "Synthetic System", OTHER, factions, conflicts, locations, facts_stamp="facts-one")


def _goal(mode="avoid_conflict", **fields):
    return Goal(ADDRESS, CHOSEN, mode, **fields)


def _entry(goal=None):
    return GoalEntry(CHOSEN, 1, AT, goal or _goal())


def _document(goal=None):
    return GoalDocument(ADDRESS, 1, CHOSEN, (_entry(goal),))


def _condition(advice, code, *, faction=None, opponent=None):
    return next(
        condition
        for condition in advice.conditions
        if condition.code == code
        and (faction is None or condition.faction == faction)
        and (opponent is None or condition.opponent == opponent)
    )


def _action(advice, identity):
    return next(action for action in advice.actions if action.rule_id == identity)


def test_absent_metadata_is_distinct_from_corruption():
    assert parse_document(None, system_address=ADDRESS) == GoalDocument(ADDRESS)
    for text in ("", " ", "null", "{}", "[]", "{broken"):
        with pytest.raises(GoalDataError):
            parse_document(text, system_address=ADDRESS)


def test_codec_preserves_exact_secondary_faction_and_tombstone():
    entry = GoalEntry("M.A. Faction Corp.", 4, AT, None)
    document = GoalDocument(ADDRESS, 7, entry.faction, (_entry(), entry))
    restored = parse_document(dump_document(document), system_address=ADDRESS)
    assert restored == document
    assert restored.entry(entry.faction) == entry
    assert restored.entry("MA Faction Corp") is None
    assert restored.entry(OTHER) is None


@pytest.mark.parametrize(
    "path,value",
    [
        (("version",), 2),
        (("version",), True),
        (("system_address",), True),
        (("system_address",), 0),
        (("system_address",), MAX_SQLITE_INTEGER + 1),
        (("revision",), True),
        (("revision",), -1),
        (("revision",), 0),
        (("revision",), MAX_SQLITE_INTEGER + 1),
        (("selected_faction",), OTHER),
        (("foreign",), "not allowed"),
        (("entries", 0, "revision"), True),
        (("entries", 0, "chosen_at"), "2026-10-12T12:00:00"),
        (("entries", 0, "goal", "system_address"), ADDRESS + 1),
        (("entries", 0, "goal", "faction"), OTHER),
        (("entries", 0, "goal", "mode"), "capture_control"),
        (("entries", 0, "goal", "foreign"), "not allowed"),
    ],
)
def test_closed_schema_rejects_foreign_or_coerced_data(path, value):
    raw = json.loads(dump_document(_document()))
    target = raw
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(GoalDataError):
        parse_document(json.dumps(raw), system_address=ADDRESS)


def test_duplicate_json_names_and_nonfinite_literals_are_not_silently_accepted():
    text = dump_document(_document())
    duplicate = text.replace('"revision":1', '"revision":1,"revision":1', 1)
    with pytest.raises(GoalDataError, match="duplicate_json_key"):
        parse_document(duplicate, system_address=ADDRESS)
    for literal in ("NaN", "Infinity", "-Infinity"):
        raw = text.replace('"revision":1', '"revision":' + literal, 1)
        with pytest.raises(GoalDataError, match="nonfinite_json_number"):
            parse_document(raw, system_address=ADDRESS)
    with pytest.raises(GoalDataError, match="address_mismatch"):
        parse_document(text, system_address=ADDRESS + 1)
    huge = text.replace('"revision":1', '"revision":' + "9" * 5000, 1)
    with pytest.raises(GoalDataError):
        parse_document(huge, system_address=ADDRESS)


def test_folded_name_collision_is_rejected_without_merging_exact_names():
    first = GoalEntry("MA Corp", 1, AT, Goal(ADDRESS, "MA Corp", "avoid_conflict"))
    second = GoalEntry("M.A. Corp.", 2, AT, None)
    with pytest.raises(GoalDataError, match="ambiguous_faction") as caught:
        dump_document(GoalDocument(ADDRESS, 2, first.faction, (first, second)))
    assert caught.value.faction == second.faction


def test_utf8_and_document_bounds_include_tombstones():
    faction = "é" * 256
    valid = GoalDocument(ADDRESS, 1, faction, (GoalEntry(faction, 1, AT, None),))
    assert parse_document(dump_document(valid), system_address=ADDRESS) == valid
    with pytest.raises(GoalDataError, match="faction"):
        dump_document(replace(valid, entries=(GoalEntry(faction + "é", 1, AT, None),)))
    entries = tuple(GoalEntry(f"Faction {index}", index + 1, AT, None) for index in range(MAX_ENTRIES))
    document = GoalDocument(ADDRESS, MAX_ENTRIES, entries[0].faction, entries)
    assert len(parse_document(dump_document(document), system_address=ADDRESS).entries) == MAX_ENTRIES
    with pytest.raises(GoalDataError, match="entries_size"):
        dump_document(
            replace(
                document, revision=MAX_ENTRIES + 1, entries=(*entries, GoalEntry("One more", MAX_ENTRIES + 1, AT, None))
            )
        )
    with pytest.raises(GoalDataError, match="document_size"):
        parse_document(" " * (MAX_DOCUMENT_BYTES + 1), system_address=ADDRESS)
    with pytest.raises(GoalDataError, match="state_key"):
        validate_goal_structure(_goal("observe_state", state_key="x" * 65))


@pytest.mark.parametrize(
    "bounds", [(True, 1), (0, float("nan")), (0, float("inf")), (-0.1, 1), (0.7, 0.2), (0, 1.1), (0, 10**1000)]
)
def test_influence_bounds_are_explicit_finite_fractions(bounds):
    with pytest.raises(GoalDataError):
        dump_document(_document(_goal("maintain_influence", influence_bounds=bounds)))


def test_structural_validity_does_not_retarget_or_require_present_facts(book):
    goal = _goal("prepare_conflict", opponent=OTHER)
    validate_goal_structure(goal)
    conditions = validate_goal(goal, _facts(_faction(OTHER)), book)
    assert next(condition for condition in conditions if condition.code == "faction_present").status == "unmet"
    # It can still be retained for the named absent faction.
    assert parse_document(dump_document(_document(goal)), system_address=ADDRESS).entry(CHOSEN).goal == goal


@pytest.mark.parametrize("influence", [None, True, float("nan"), float("inf"), -0.1, 1.1, 10**1000])
def test_t08_unknown_invalid_influence_never_becomes_zero_or_a_trigger(book, influence):
    advice = advise(_facts(_faction(influence=influence), _faction(OTHER, 0.3)), _entry(), book, now=NOW)
    assert _condition(advice, "pair_gap").value is None
    assert _condition(advice, "pair_gap").status == "unknown"
    assert advice.reason_code == "influence_unknown"
    assert {action.rule_id for action in advice.actions} == {"BGO-A14"}


def test_t08_zero_unrounded_gap_and_per_faction_community_floor(book):
    zero = advise(_facts(_faction(influence=0), _faction(OTHER, 0.3)), _entry(), book, now=NOW)
    assert _condition(zero, "pair_gap").value == pytest.approx(0.3)
    floor = book.claim("BGO-R02").value
    goal = _goal("prepare_conflict", opponent=OTHER)
    at_boundary = advise(_facts(_faction(influence=floor), _faction(OTHER, floor)), _entry(goal), book, now=NOW)
    assert _condition(at_boundary, "community_floor", faction=CHOSEN).status == "unknown"
    assert _condition(at_boundary, "community_floor", faction=OTHER).status == "unknown"
    assert _condition(at_boundary, "meeting_unconfirmed").status == "unknown"
    assert at_boundary.status != "ready"
    close = advise(_facts(_faction(influence=0.3001), _faction(OTHER, 0.2999)), _entry(goal), book, now=NOW)
    assert _condition(close, "pair_gap").value == pytest.approx(0.0002)
    assert not any(condition.code == "meeting_unconfirmed" for condition in close.conditions)
    assert "BGO-M02" in close.warning_ids
    assert "BGO-M03" in close.warning_ids


@pytest.mark.parametrize("opponent", [CHOSEN, "Absent Faction"])
def test_t09_same_or_absent_opponent_is_infeasible_without_rewriting_goal(book, opponent):
    entry = _entry(_goal("prepare_conflict", opponent=opponent))
    advice = advise(_facts(_faction(), _faction(OTHER)), entry, book, now=NOW)
    assert advice.entry == entry
    assert advice.status == "unavailable"
    assert advice.reason_code == "opponent_present"
    assert not advice.actions


def test_t09_governments_do_not_synthesize_native_origin_ethos_or_conflict_type(book):
    entry = _entry(_goal("prepare_conflict", opponent=OTHER, preferred_conflict_type="war"))
    facts = _facts(_faction(government="Corporate"), _faction(OTHER, 0.4, government="Corporate"))
    advice = advise(facts, entry, book, now=NOW)
    assert _condition(advice, "type_to_confirm").status == "unknown"
    assert not any(action.rule_id in ("BGO-A10", "BGO-A11") for action in advice.actions)
    invalid = advise(facts, _entry(replace(entry.goal, preferred_conflict_type="banana")), book, now=NOW)
    assert invalid.reason_code == "conflict_preference_known" and not invalid.actions


def _conflict(book, *, type_key="election", phase="active", current=True, age=1):
    state = book.conflict_state(type_key).key
    fields = {phase: (state,)}
    facts = _facts(
        _faction(influence=0.3, **fields),
        _faction(OTHER, 0.3, **fields),
        conflicts=(
            ConflictFacts(
                CHOSEN,
                OTHER,
                type_key,
                phase,
                "Chosen stake",
                "Other stake",
                2,
                1,
                _proof("conflict", age=age),
                current,
            ),
        ),
    )
    return facts, state


def test_t10_received_election_overrides_armed_preference_and_freezes_both_influences(book):
    facts, _state = _conflict(book)
    goal = _goal("prepare_conflict", opponent=OTHER, preferred_conflict_type="war")
    prepared = advise(facts, _entry(goal), book, now=NOW)
    assert prepared.status == "blocked"
    assert _condition(prepared, "received_conflict").value == "election"
    assert _condition(prepared, "conflict_preference_mismatch").value == "election"
    assert {action.rule_id for action in prepared.actions} == {"BGO-A14"}
    avoided = advise(facts, _entry(), book, now=NOW)
    assert avoided.entry.goal.mode == "avoid_conflict"
    assert avoided.status == "blocked" and "BGO-M05" in avoided.warning_ids
    other_goal = Goal(ADDRESS, OTHER, "maintain_influence", influence_bounds=(0.1, 0.2))
    other_entry = GoalEntry(OTHER, 1, AT, other_goal)
    assert advise(facts, other_entry, book, now=NOW).status == "blocked"


@pytest.mark.parametrize("phase", ["pending", "recovering"])
def test_t10_pending_and_recovery_are_received_phases_without_combat(book, phase):
    facts, _state = _conflict(book, type_key="war", phase=phase)
    advice = advise(facts, _entry(_goal("prepare_conflict", opponent=OTHER)), book, now=NOW)
    assert _condition(advice, "conflict_phase").value == phase
    assert not any(action.rule_id in ("BGO-A10", "BGO-A11") for action in advice.actions)
    principal = replace(facts, factions=tuple(replace(faction, state="War") for faction in facts.factions))
    redundant = advise(principal, _entry(_goal("resolve_state", state_key="War")), book, now=NOW)
    assert redundant.reason_code == "state_current"


def test_t10_active_history_and_old_or_one_sided_proof_cannot_authorize_combat(book):
    facts, state = _conflict(book, type_key="war", current=False)
    historical = advise(facts, _entry(_goal("resolve_state", state_key=state)), book, now=NOW)
    assert historical.reason_code == "conflict_not_current"
    assert not any(action.rule_id == "BGO-A10" for action in historical.actions)
    old, state = _conflict(book, type_key="war", age=book.stale_hours + 1)
    old_advice = advise(old, _entry(_goal("resolve_state", state_key=state)), book, now=NOW)
    assert old_advice.status == "unavailable"
    one_sided = replace(
        facts,
        conflicts=(replace(facts.conflicts[0], current=True),),
        factions=(facts.factions[0], replace(facts.factions[1], active=())),
    )
    assert not any(
        action.rule_id == "BGO-A10"
        for action in advise(one_sided, _entry(_goal("resolve_state", state_key=state)), book, now=NOW).actions
    )


def test_t10_current_active_conflict_support_is_attributed_and_still_conditional(book):
    facts, state = _conflict(book, type_key="war")
    advice = advise(facts, _entry(_goal("resolve_state", state_key=state)), book, now=NOW)
    action = _action(advice, "BGO-A10")
    assert action.beneficiary == CHOSEN and action.victim == OTHER
    assert action.location_id is None
    assert action.status == "conditional"
    assert any(
        condition.code == "conflict_activity" and condition.status == "unknown" for condition in action.conditions
    )
    assert "conflict" in action.evidence_ids


def test_t14_secondary_economy_survives_control_change_and_simultaneous_conflict(book):
    facts, state = _conflict(book, type_key="war")
    secondary = replace(facts.factions[0], active=(state, "Boom", "CivilLiberty"))
    facts = replace(facts, factions=(secondary, facts.factions[1]))
    advice = advise(facts, _entry(_goal("favor_state", state_key="Boom")), book, now=NOW)
    assert advice.entry.faction == CHOSEN
    assert _action(advice, "BGO-A01").beneficiary == CHOSEN
    assert _action(advice, "BGO-A02").beneficiary == CHOSEN
    assert "BGO-M07" in advice.warning_ids
    assert _condition(advice, "influence_not_frozen").status == "unmet"
    assert {condition.state_key for condition in advice.conditions if condition.code == "observed_state"} == {
        state,
        "Boom",
        "CivilLiberty",
    }
    security = advise(facts, _entry(_goal("favor_state", state_key="CivilLiberty")), book, now=NOW)
    assert _action(security, "BGO-A03").beneficiary == CHOSEN


def test_t14_recovering_state_is_not_a_current_problem_and_unknown_is_observation_only(book):
    facts = _facts(_faction(recovering=("Famine", "FutureState")), _faction(OTHER, 0.4))
    response = advise(facts, _entry(_goal("resolve_state", state_key="Famine")), book, now=NOW)
    assert response.status == "unavailable"
    assert "BGO-M14" in response.warning_ids
    for key in ("None", "ColdWar", "FutureState"):
        observe = advise(facts, _entry(_goal("observe_state", state_key=key)), book, now=NOW)
        assert observe.status == "observation"
        assert {action.rule_id for action in observe.actions} == {"BGO-A14"}
        favor = advise(facts, _entry(_goal("favor_state", state_key=key)), book, now=NOW)
        assert favor.reason_code == "state_capability"
        assert not favor.actions


def test_t15_recent_market_does_not_rejuvenate_owner_or_invent_a_contract(book):
    retained = _proof("owner", quality="retained")
    location = LocationFacts(
        "42",
        "Received Station",
        owner=CHOSEN,
        services=("Market",),
        owner_evidence=retained,
        services_evidence=_proof("service"),
        market_evidence=_proof("market"),
    )
    facts = _facts(_faction(active=("Boom",)), _faction(OTHER, 0.4), locations=(location,))
    advice = advise(facts, _entry(_goal("favor_state", state_key="Boom")), book, now=NOW)
    sale = _action(advice, "BGO-A01")
    assert sale.beneficiary == CHOSEN and sale.location_id is None
    assert sale.status == "conditional"
    assert next(condition for condition in sale.conditions if condition.code == "station_owner").status == "unknown"
    mission = _action(advice, "BGO-A02")
    assert mission.location_id is None and mission.victim is None
    assert all(condition.status == "unknown" for condition in mission.conditions)


def test_t15_bounty_issuer_and_negative_victim_are_not_substituted_by_controller(book):
    facts = _facts(_faction(active=("Bust", "CivilLiberty")), _faction(OTHER, 0.4))
    negative = advise(facts, _entry(_goal("favor_state", state_key="Bust")), book, now=NOW)
    raid = _action(negative, "BGO-A12")
    assert raid.victim == CHOSEN and raid.beneficiary is None
    assert raid.location_id is None
    assert (
        next(condition for condition in raid.conditions if condition.code == "victim_asset_owner").status == "unknown"
    )
    positive = advise(facts, _entry(_goal("favor_state", state_key="CivilLiberty")), book, now=NOW)
    bounty = _action(positive, "BGO-A03")
    assert bounty.beneficiary == CHOSEN
    assert next(condition for condition in bounty.conditions if condition.code == "bounty_issuer").status == "unknown"


def test_t16_user_policy_in_range_still_checks_every_rival_not_just_runner_up(book):
    facts = _facts(
        _faction(influence=0.5),
        _faction(OTHER, 0.8),
        _faction("Close Secondary", 0.499),
        _faction("Small Faction", 0.01),
    )
    goal = _goal("maintain_influence", influence_bounds=(0.45, 0.65))
    advice = advise(facts, _entry(goal), book, now=NOW)
    assert advice.status == "observation" and advice.reason_code == "influence_in_range"
    rivals = {condition.opponent for condition in advice.conditions if condition.code == "pair_gap"}
    assert rivals == {OTHER, "Close Secondary", "Small Faction"}
    assert _condition(advice, "policy_pair_near", opponent="Close Secondary").status == "met"
    assert "BGO-M09" in advice.warning_ids
    above = advise(
        replace(facts, factions=(replace(facts.factions[0], influence=0.7), *facts.factions[1:])),
        _entry(goal),
        book,
        now=NOW,
    )
    assert above.reason_code == "stop_faction_support"
    assert not any(action.beneficiary == CHOSEN for action in above.actions)


def test_prepare_direction_and_all_alternative_countereffects_keep_exact_beneficiary(book):
    goal = _goal("prepare_conflict", opponent=OTHER)
    facts = _facts(_faction(influence=0.4), _faction(OTHER, 0.3), _faction("Third Faction", 0.301))
    advice = advise(facts, _entry(goal), book, now=NOW)
    support = _action(advice, "BGO-A13")
    assert support.beneficiary == OTHER
    assert _condition(advice, "pair_gap", faction=OTHER, opponent="Third Faction").value == pytest.approx(0.001)
    assert _action(advice, "BGO-A12").victim == CHOSEN
    below = advise(
        replace(facts, factions=(replace(facts.factions[0], influence=0.2), *facts.factions[1:])),
        _entry(goal),
        book,
        now=NOW,
    )
    assert _action(below, "BGO-A13").beneficiary == CHOSEN


def test_t20_catalogue_union_is_dynamic_and_unknown_does_not_acquire_recipe(book):
    known_keys = tuple(state.key for state in book.states)
    baseline = catalogue(book, known_keys)
    expanded = catalogue(book, (*known_keys, "RegistryFuture"), ("RawFuture", "RawFuture"))
    assert len(expanded) == len(baseline) + 2
    future = next(state for state in expanded if state.key == "RawFuture")
    assert future.knowledge == "insufficient" and not future.favor and not future.resolve
    assert not future.action_ids
    assert tuple(state.key for state in expanded) == tuple(
        sorted({state.key for state in expanded}, key=lambda key: (key.casefold(), key))
    )


def test_absent_rulebook_has_no_capability_or_policy():
    empty = parse_rules({}).bgs_goals
    advice = advise(_facts(_faction()), _entry(_goal("observe_state", state_key="Future")), empty, now=NOW)
    assert advice.status == "unavailable" and advice.reason_code == "mode_supported"
    assert not advice.actions
    assert catalogue(empty, ("Future",))[0].knowledge == "insufficient"


@pytest.mark.parametrize(
    "proof",
    [
        Evidence("unknown"),
        _proof("retained", quality="retained"),
        _proof("future", age=-1),
        replace(_proof("source"), source=None),
    ],
)
def test_missing_specific_freshness_stays_conditional(book, proof):
    faction = replace(_faction(active=("Boom",)), states_evidence=proof)
    advice = advise(
        _facts(faction, _faction(OTHER, 0.4)), _entry(_goal("favor_state", state_key="Boom")), book, now=NOW
    )
    assert _condition(advice, "goal_evidence").status == "unknown"
    assert advice.status == "conditional" and "BGO-M13" in advice.warning_ids


def test_models_are_transitively_immutable_and_advice_deterministic(book):
    states = ["Boom"]
    faction = _faction(active=states)
    states.append("Bust")
    assert faction.active == ("Boom",)
    with pytest.raises(FrozenInstanceError):
        faction.name = OTHER
    facts = _facts(faction, _faction(OTHER, 0.4))
    entry = _entry(_goal("favor_state", state_key="Boom"))
    first = advise(facts, entry, book, now=NOW)
    assert isinstance(first, Advice) and all(isinstance(action, Action) for action in first.actions)
    assert first == advise(facts, entry, book, now=NOW)
    assert first.facts_stamp == "facts-one" and first.rules_stamp == book.stamp
    assert first.calculated_at == AT
    assert isinstance(first.conditions, tuple) and isinstance(first.actions, tuple)
    with pytest.raises(FrozenInstanceError):
        first.status = "ready"
