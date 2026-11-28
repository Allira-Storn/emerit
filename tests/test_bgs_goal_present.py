# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Counterexamples for incompatible pair advice and independently attributed facts."""

from datetime import UTC, datetime

import pytest

from emerit import bgs_goal_present, bgs_goals, sheet, terms
from emerit.rules import load_rules

NOW = datetime(2026, 10, 12, 10, tzinfo=UTC)
STAMP = NOW.isoformat()
OLD = "2026-09-20T09:00:00Z"
ADDRESS = 901
FACTION = "Synthetic chosen faction"
LOW = "Synthetic lower rival"
HIGH = "Synthetic higher rival"


def _proof(key, *, at=STAMP, quality="observation", reasons=()):
    return bgs_goals.Evidence(key, "synthetic:" + key, at, at, quality, reasons)


def _faction(name=FACTION, influence=0.3, **fields):
    defaults = dict(influence_evidence=_proof(name + ":influence"), states_evidence=_proof(name + ":states"))
    defaults.update(fields)
    return bgs_goals.FactionFacts(name, influence, **defaults)


def _context(goal, *factions, conflicts=()):
    rules = load_rules()
    entry = bgs_goals.GoalEntry(FACTION, 1, STAMP, goal)
    facts = bgs_goals.BgsFacts(ADDRESS, "Synthetic system", HIGH, factions, conflicts, facts_stamp="synthetic")
    document = bgs_goals.GoalDocument(ADDRESS, 1, FACTION, (entry,))
    advice = bgs_goals.advise(facts, entry, rules.bgs_goals, now=NOW)
    return bgs_goals.GoalContext(ADDRESS, document, facts, advice=advice), rules


def _render(context, rules):
    return sheet.render_text(bgs_goal_present.document(context, rules, lang="fr", terms_code="fr"))


@pytest.mark.parametrize("rivals", [(0.25, 0.35), (0.35, 0.4)])
def test_avoid_all_pairs_does_not_offer_incompatible_strategies(rivals):
    goal = bgs_goals.Goal(ADDRESS, FACTION, "avoid_conflict")
    context, rules = _context(goal, _faction(), _faction(LOW, rivals[0]), _faction(HIGH, rivals[1]))
    assert context.advice.reason_code == "choice_required"
    assert {action.rule_id for action in context.advice.actions} == {"BGO-A14"}
    assert {
        item.opponent for item in context.advice.conditions if item.code == "pair_gap" and item.faction == FACTION
    } == {LOW, HIGH}
    summary = bgs_goal_present.summary(context, rules, lang="fr", terms_code="fr")
    assert len(summary) <= 5
    assert any("Choisis une faction adverse" in text for text in summary)


def test_explicit_opponent_keeps_direction_and_other_pairs_visible():
    goal = bgs_goals.Goal(ADDRESS, FACTION, "avoid_conflict", opponent=LOW)
    context, _rules = _context(goal, _faction(), _faction(LOW, 0.25), _faction(HIGH, 0.35))
    assert context.advice.reason_code != "choice_required"
    assert any(action.beneficiary == FACTION for action in context.advice.actions)
    assert not any(action.beneficiary == HIGH for action in context.advice.actions)
    assert any(item.opponent == HIGH for item in context.advice.conditions if item.code == "pair_gap")


@pytest.mark.parametrize("state", ["TerroristAttack", "NaturalDisaster"])
def test_unknown_response_effect_does_not_become_a_mission_recipe(state):
    goal = bgs_goals.Goal(ADDRESS, FACTION, "resolve_state", state_key=state)
    context, rules = _context(goal, _faction(active=(state,)))
    assert context.advice.status == "unavailable"
    assert context.advice.reason_code == "observed_response_missing"
    assert {action.rule_id for action in context.advice.actions} == {"BGO-A14"}
    assert any(
        item.code == "missing_response_effect" and item.status == "unknown" for item in context.advice.conditions
    )
    assert context.document.entry(FACTION).goal == goal
    assert "n’a pas été observé" in _render(context, rules)


@pytest.mark.parametrize("proof", [_proof("states"), _proof("states", at=OLD, quality="retained")])
def test_continued_support_warns_of_possible_other_state_without_promising_transition(proof):
    goal = bgs_goals.Goal(ADDRESS, FACTION, "favor_state", state_key="Boom")
    context, rules = _context(goal, _faction(active=("Boom",), states_evidence=proof))
    condition = next(item for item in context.advice.conditions if item.code == "continued_support_state")
    assert condition.state_key == rules.bgs_goals.state("Boom").continued_support_state
    assert condition.status == "unknown" and "BGO-R04" in condition.claim_ids
    rendered = _render(context, rules)
    assert terms.term("bgs_state", condition.state_key, "fr") in rendered
    assert "Si l’état" in rendered and "toujours actif" in rendered
    assert "ne garantit pas que l’état" in rendered and "se maintienne" in rendered


def test_recovery_and_unknown_states_have_their_own_provenance():
    goal = bgs_goals.Goal(ADDRESS, FACTION, "observe_state", state_key="Famine")
    recovering = _faction(
        state="Famine", recovering=("Famine",), states_evidence=_proof("old-states", at=OLD, quality="retained")
    )
    unknown = _faction(
        LOW, 0.2, states_evidence=bgs_goals.Evidence("malformed", quality="missing", reason_codes=("malformed_states",))
    )
    absent = _faction(HIGH, 0.5)
    context, rules = _context(goal, recovering, unknown, absent)
    document = bgs_goal_present.document(context, rules, lang="fr", terms_code="fr")
    rows = next(
        block.rows
        for section in document.sections
        if section.key == "card:bgs_goal:facts"
        for _, block in section.blocks
        if isinstance(block, sheet.Table)
    )
    assert STAMP in rows[0][1] and OLD not in rows[0][1]
    assert OLD in rows[0][2] and STAMP not in rows[0][2]
    assert "En récupération" in rows[0][2] and "Actif :" not in rows[0][2]
    assert "actualité non confirmée" in rows[0][2]
    assert "États inconnus" in rows[1][2] and "Aucun état signalé" not in rows[1][2]
    assert "Aucun état signalé" in rows[2][2]


def test_principal_state_alone_does_not_acquire_an_active_phase():
    goal = bgs_goals.Goal(ADDRESS, FACTION, "observe_state", state_key="Boom")
    context, rules = _context(goal, _faction(state="Boom"))
    text = _render(context, rules)
    assert "phase non confirmée" in text
    assert "Actif :" not in text


def test_principal_only_response_waits_for_explicit_phase_and_preserves_the_goal():
    goal = bgs_goals.Goal(ADDRESS, FACTION, "resolve_state", state_key="Famine")
    unknown, rules = _context(goal, _faction(state="Famine"))
    phase = next(item for item in unknown.advice.conditions if item.code == "state_current")
    assert phase.status == "unknown" and phase.value == "unknown"
    assert unknown.advice.reason_code == "state_phase_unknown" and unknown.advice.status == "unavailable"
    assert {action.rule_id for action in unknown.advice.actions} == {"BGO-A14"}
    assert unknown.document.entry(FACTION).goal == goal
    assert "Cette action favorise" not in _render(unknown, rules)
    actual, _ = _context(goal, _faction(state="Famine", active=("Famine",)))
    assert next(item for item in actual.advice.conditions if item.code == "state_current").value == "active"
    assert "BGO-A04" in {action.rule_id for action in actual.advice.actions}


def test_principal_only_conflict_cannot_certify_current_combat_or_unfrozen_influence():
    goal = bgs_goals.Goal(ADDRESS, FACTION, "resolve_state", state_key="War")
    conflict = bgs_goals.ConflictFacts(FACTION, HIGH, "war", "active", evidence=_proof("conflict"), current=True)
    context, _rules = _context(goal, _faction(state="War"), _faction(HIGH, 0.4, state="War"), conflicts=(conflict,))
    assert context.advice.reason_code == "state_phase_unknown"
    assert next(item for item in context.advice.conditions if item.code == "influence_not_frozen").status == "unknown"
    assert next(item for item in context.advice.conditions if item.code == "received_conflict").status == "unknown"
    assert {action.rule_id for action in context.advice.actions} == {"BGO-A14"}


def test_scoped_conflict_facts_require_both_parties_explicit_active_phases(tmp_path, monkeypatch):
    from emerit import strategy
    from emerit.storage import db, repo, schema

    monkeypatch.setattr(repo, "now_iso", lambda: STAMP)
    conn = db.connect(tmp_path / "invented.sqlite3")
    schema.initialize(conn)
    rows = [{"name": FACTION, "state": "War", "influence": 0.3}, {"name": HIGH, "state": "War", "influence": 0.4}]
    conflict = {"faction1": FACTION, "faction2": HIGH, "war_type": "war", "status": "active"}
    rules = load_rules()
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.upsert_system(conn, ADDRESS, "Synthetic system", 0.0, 0.0, 0.0, STAMP)
        repo.set_system_factions(conn, ADDRESS, rows, STAMP, "synthetic")
        repo.record_faction_history(conn, ADDRESS, rows, FACTION, [conflict], STAMP, "synthetic", zone_checked=True)
        conn.execute("COMMIT")
        unknown = strategy.bgs_facts(conn, rules, ADDRESS, NOW)
        assert not unknown.conflicts[0].current
        assert "actualité n’est pas confirmée" in " ".join(
            bgs_goal_present.editor_context(
                bgs_goals.GoalContext(ADDRESS, bgs_goals.GoalDocument(ADDRESS), unknown),
                bgs_goals.Goal(ADDRESS, FACTION, "prepare_conflict", opponent=HIGH),
                rules,
                lang="fr",
                terms_code="fr",
            )
        )
        for row in rows:
            row["active"] = ["War"]
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_factions(conn, ADDRESS, rows, STAMP, "synthetic")
        conn.execute("COMMIT")
        current = strategy.bgs_facts(conn, rules, ADDRESS, NOW)
        assert current.conflicts[0].current
    finally:
        conn.close()


def test_sources_keep_publication_reading_status_and_locator_distinct():
    goal = bgs_goals.Goal(ADDRESS, FACTION, "avoid_conflict", opponent=HIGH)
    context, rules = _context(goal, _faction(), _faction(HIGH, 0.4))
    text = _render(context, rules)
    assert "Guide communautaire reçu auparavant" in text
    assert "Publication : Date inconnue · Lecture : 2026-10-11" in text
    assert "dernière réouverture de ce guide a échoué" in text
    assert rules.bgs_goals.claim("BGO-R01").locator in text
    assert "Guide communautaire provisoire" in text
    assert "Publication : Date inconnue · Lecture : 2026-10-12" in text
    economy, _ = _context(bgs_goals.Goal(ADDRESS, FACTION, "favor_state", state_key="Boom"), _faction(active=("Boom",)))
    economic_text = _render(economy, rules)
    assert "Source officielle historique" in economic_text
    assert "Publication : 2018-10-29 · Lecture : 2026-10-12" in economic_text
    assert "documentés historiquement" in economic_text


@pytest.mark.parametrize(
    "kind,expected,excluded",
    [("war", "BGO-A10", "BGO-A11"), ("civilwar", "BGO-A10", "BGO-A11"), ("election", "BGO-A11", "BGO-A10")],
)
def test_received_conflict_type_keeps_combat_and_noncombat_responses_distinct(kind, expected, excluded):
    rules = load_rules()
    state = rules.bgs_goals.conflict_state(kind).key
    conflict = bgs_goals.ConflictFacts(FACTION, HIGH, kind, "active", evidence=_proof("conflict"), current=True)
    goal = bgs_goals.Goal(ADDRESS, FACTION, "resolve_state", state_key=state)
    context, rules = _context(
        goal, _faction(active=(state,)), _faction(HIGH, 0.4, active=(state,)), conflicts=(conflict,)
    )
    assert expected in {action.rule_id for action in context.advice.actions}
    assert excluded not in {action.rule_id for action in context.advice.actions}
    text = _render(context, rules)
    assert terms.term("bgs_state", state, "fr") in text
    assert "l’état ?" not in text
    if kind == "election":
        assert "sans combat" in text
