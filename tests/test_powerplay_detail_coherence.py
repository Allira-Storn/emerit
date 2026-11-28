# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A consulted Powerplay card uses current facts without rebuilding its cached dashboard."""

from __future__ import annotations

import copy
import sqlite3
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from emerit import i18n, market_selection, share, strategy
from emerit.msg import say
from emerit.observations import pp_observation_from_event
from emerit.powerplay import iso_utc
from emerit.storage import repo
from tests.test_market_selection_privacy import HOME, RACE, private_views  # noqa: F401
from tests.test_strategy import ALD, ARCHER, NOW, RULES, VALE, _factions, _sample, _system

OTHER = 503


def _seed(conn: sqlite3.Connection, kind: str, *, x: float = 10.0) -> strategy.Prefs:
    """All constructors receive the fixed test moment; no engine or Qt is needed."""
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, HOME, "Public Home", 0, power=ALD, state="Stronghold", progress=0.5)
    _system(conn, OTHER, "Public Other", 20, power=ALD, state="Fortified", progress=-0.01)
    _system(
        conn,
        RACE,
        "Public Consulted",
        x,
        power=ALD if kind == "defense" else ARCHER if kind == "attack" else None,
        state="Exploited" if kind != "acquisition" else None,
        progress=0.02 if kind == "defense" else 0.0006 if kind == "attack" else None,
        reinforcement=60_587,
        undermining=105_000,
        conflict=[{"Power": ALD, "ConflictProgress": 0.9}, {"Power": ARCHER, "ConflictProgress": 0.89}]
        if kind == "acquisition"
        else None,
        faction=VALE,
    )
    _sample(conn, RACE, iso_utc(NOW - timedelta(hours=25)), 0, 1000)
    _sample(conn, RACE, iso_utc(NOW - timedelta(hours=1)), 60_587, 105_000)
    _factions(conn, RACE, [(VALE, 0.40, []), ("Rivale", 0.37, []), ("Tierce", 0.23, [])])
    conn.execute("COMMIT")
    return strategy.Prefs(
        power=ALD,
        faction=VALE,
        reference=(0, 0, 0),
        reference_name="Public Home",
        target_systems=frozenset({RACE}),
    )


def _observe(conn: sqlite3.Connection, kind: str) -> None:
    event: dict[str, Any] = {
        "event": "FSDJump",
        "timestamp": iso_utc(NOW - timedelta(minutes=1)),
        "SystemAddress": RACE,
        "StarSystem": "Public Consulted",
        "ControllingPower": ALD if kind == "defense" else ARCHER if kind == "attack" else None,
        "Powers": [ALD] if kind == "defense" else [ARCHER] if kind == "attack" else [],
        "PowerplayState": "Exploited" if kind != "acquisition" else None,
        "PowerplayStateControlProgress": 0.02 if kind == "defense" else 0.0006 if kind == "attack" else None,
        "PowerplayStateReinforcement": 60_587,
        "PowerplayStateUndermining": 115_000,
    }
    if kind == "acquisition":
        event["PowerplayConflictProgress"] = [
            {"Power": ALD, "ConflictProgress": 0.95},
            {"Power": ARCHER, "ConflictProgress": 0.93},
        ]
    observation = pp_observation_from_event(event, source="eddn", gateway_at=None)
    assert observation is not None
    conn.execute("BEGIN IMMEDIATE")
    repo.record_pp_observation(conn, observation)
    conn.execute("COMMIT")


def _pp(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [card for card in cards if card["key"] in (f"pp:{RACE}", f"acq:{RACE}")]


def _cards(view: dict[str, Any]) -> list[dict[str, Any]]:
    return [card for section in view["sections"] for card in section["cards"] if card["address"] == RACE]


def _detail(conn, prefs, view, monkeypatch, *, moment=NOW, admitted_ranking_run=None):
    """Call real constructors, count their scope, and reject a global build inside detail."""
    contexts: list[Any] = []
    constructed: list[str] = []
    with monkeypatch.context() as local:
        context = strategy._context

        def counted_context(*args, **kwargs):
            result = context(*args, **kwargs)
            contexts.append(result)
            return result

        local.setattr(strategy, "_context", counted_context)
        local.setattr(strategy, "build", lambda *_args, **_kwargs: pytest.fail("detail must not rebuild the dashboard"))

        def counted_card(name, constructor):
            def call(*args, **kwargs):
                constructed.append(name)
                return constructor(*args, **kwargs)

            return call

        for name in ("_defense_card", "_attack_card", "_acquisition_card"):
            local.setattr(strategy, name, counted_card(name, getattr(strategy, name)))
        data = strategy.detail(conn, RULES, prefs, RACE, moment, view=view, admitted_ranking_run=admitted_ranking_run)
    assert data is not None and len(contexts) == 1 and len(constructed) <= 1
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    return data, constructed


@pytest.mark.parametrize("kind", ["defense", "attack", "acquisition"])
def test_each_consulted_branch_matches_a_real_fresh_build_after_a_committed_observation(conn, monkeypatch, kind):
    prefs = _seed(conn, kind)
    old = strategy.build(conn, RULES, prefs, NOW)
    saved = copy.deepcopy(old)
    _observe(conn, kind)
    fresh = strategy.build(conn, RULES, prefs, NOW)
    expected = _pp(_cards(fresh))
    assert len(expected) == 1 and expected != _pp(_cards(old))
    data, constructed = _detail(conn, prefs, old, monkeypatch)
    assert _pp(data["cards"]) == expected
    assert constructed == [f"_{kind}_card"]
    assert strategy.metrics_sections(expected) == [
        section for section in data["document"].sections if section.key == f"metrics:{expected[0]['key']}"
    ]
    assert expected[0]["observed_at"] == data["observed_at"]
    assert [card for card in data["cards"] if card not in _pp(data["cards"])] == [
        card for card in _cards(old) if card not in _pp(_cards(old))
    ]
    assert old == saved


@pytest.mark.parametrize(
    "previous,current",
    [
        ("defense", "attack"),
        ("defense", "acquisition"),
        ("attack", "defense"),
        ("attack", "acquisition"),
        ("acquisition", "defense"),
        ("acquisition", "attack"),
    ],
)
def test_a_state_transition_replaces_the_old_card_type_instead_of_keeping_stale_metrics(
    conn, monkeypatch, previous, current
):
    prefs = _seed(conn, previous)
    old = strategy.build(conn, RULES, prefs, NOW)
    _observe(conn, current)
    expected = _pp(_cards(strategy.build(conn, RULES, prefs, NOW)))
    assert len(expected) == 1
    data, constructed = _detail(conn, prefs, old, monkeypatch)
    assert _pp(data["cards"]) == expected and constructed == [f"_{current}_card"]
    assert expected[0]["power"] == data["power"]
    if current == "acquisition":
        assert expected[0]["state"] == "Unoccupied" and data["state"] is None
    else:
        assert expected[0]["state"] == data["state"]


@pytest.mark.parametrize("blocked", ["capital", "outside", "power_filter", "unknown_state", "old_cycle", "no_reading"])
def test_a_current_filter_or_missing_reading_removes_a_former_card(conn, monkeypatch, blocked):
    kind = "attack" if blocked == "power_filter" else "defense"
    prefs = _seed(conn, kind)
    old = strategy.build(conn, RULES, prefs, NOW)
    assert len(_pp(_cards(old))) == 1
    moment = NOW
    if blocked == "outside":
        prefs = replace(prefs, radius_ly=1, target_systems=frozenset())
    elif blocked == "power_filter":
        prefs = replace(prefs, target_powers=frozenset({"Aisling Duval"}), target_systems=frozenset())
    elif blocked == "old_cycle":
        prefs = replace(prefs, target_systems=frozenset())
        moment += timedelta(days=7)
    else:
        conn.execute("BEGIN IMMEDIATE")
        if blocked == "capital":
            conn.execute("UPDATE systems SET name = 'Kamadhenu' WHERE system_address = ?", (RACE,))
        elif blocked == "unknown_state":
            conn.execute("UPDATE systems SET powerplay_state = 'Unknown' WHERE system_address = ?", (RACE,))
        else:
            conn.execute("UPDATE systems SET pp_observed_at = NULL, cycle_id = NULL WHERE system_address = ?", (RACE,))
            prefs = replace(prefs, target_systems=frozenset())
        conn.execute("COMMIT")
    assert _pp(_cards(strategy.build(conn, RULES, prefs, moment))) == []
    data, _constructed = _detail(conn, prefs, old, monkeypatch, moment=moment)
    assert _pp(data["cards"]) == []
    assert [card for card in data["cards"] if card["key"].startswith("bgs:")] == [
        card for card in _cards(old) if card["key"].startswith("bgs:")
    ]


@pytest.mark.parametrize("view", [None, {}])
def test_no_dashboard_retains_the_existing_absence_of_cards(conn, monkeypatch, view):
    prefs = _seed(conn, "defense")
    data, constructed = _detail(conn, prefs, view, monkeypatch)
    assert data["cards"] == [] and constructed == []
    assert not any(section.key.startswith("metrics:") for section in data["document"].sections)


def test_a_valid_dashboard_with_empty_sections_can_recompose_the_consulted_card(conn, monkeypatch):
    prefs = _seed(conn, "defense")
    expected = _pp(_cards(strategy.build(conn, RULES, prefs, NOW)))
    data, constructed = _detail(conn, prefs, {"sections": []}, monkeypatch)
    assert data["cards"] == expected and constructed == ["_defense_card"]


@pytest.mark.parametrize("target", ["perso", "squad"])
def test_the_real_target_kind_keeps_a_consulted_card_outside_the_configured_radius(conn, monkeypatch, target):
    prefs = _seed(conn, "defense", x=400)
    prefs = replace(prefs, radius_ly=1, squad_systems=frozenset({RACE}) if target == "squad" else frozenset())
    old = strategy.build(conn, RULES, prefs, NOW)
    _observe(conn, "defense")
    expected = _pp(_cards(strategy.build(conn, RULES, prefs, NOW)))
    data, _constructed = _detail(conn, prefs, old, monkeypatch)
    assert _pp(data["cards"]) == expected
    assert expected[0]["pinned"] and expected[0]["target"] == data["target"] == target
    assert expected[0]["distance_ly"] == 400


def test_other_cards_bgs_provenance_and_the_input_view_keep_their_order_and_contents(conn, monkeypatch):
    prefs = _seed(conn, "defense")
    old = strategy.build(conn, RULES, prefs, NOW)
    saved = copy.deepcopy(old)
    previous_bgs = [card for card in _cards(old) if card["key"].startswith("bgs:")]
    assert len(previous_bgs) == 1
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, RACE, "Public Consulted", 10, power=ALD, state="Exploited", progress=0.9, faction=VALE)
    conn.execute("DELETE FROM pp_observations WHERE system_address = ?", (RACE,))
    conn.execute("COMMIT")
    expected = _pp(_cards(strategy.build(conn, RULES, prefs, NOW)))
    assert len(expected) == 1 and expected[0]["section"] == "defend_later"
    data, _constructed = _detail(conn, prefs, old, monkeypatch)
    assert data["cards"] == previous_bgs + expected
    assert data["cards"][0]["observed_at"] == previous_bgs[0]["observed_at"]
    assert old == saved


@pytest.mark.parametrize("code", ["fr", "en"])
def test_current_personal_effort_and_plan_match_the_real_build_without_changing_public_projections(
    conn,
    monkeypatch,
    private_views,  # noqa: F811
    code,
):
    old, current = private_views
    saved = copy.deepcopy(private_views)
    prefs = strategy.Prefs(power=ALD, target_systems=frozenset({RACE}), squad_systems=frozenset({RACE}))
    # This core-layer fixture supplies its synthetic run explicitly, as it
    # already did for both `private_views`; it does not prove Engine admission.
    run_id = repo.latest_candidate_run(conn)["run_id"]
    without_admission = _pp(_cards(strategy.build(conn, RULES, prefs, NOW)))
    assert without_admission[0]["private_actions"] == [] and "effort" not in without_admission[0]["raw"]
    unadmitted_detail, _ = _detail(conn, prefs, old, monkeypatch)
    assert _pp(unadmitted_detail["cards"]) == without_admission
    expected = _pp(_cards(strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=run_id)))
    data, _constructed = _detail(conn, prefs, old, monkeypatch, admitted_ranking_run=run_id)
    assert _pp(data["cards"]) == expected == _pp(_cards(current))
    card = expected[0]
    lang = i18n.lang(code)
    plan = say(strategy.local_actions(card)[0], lang, code)
    assert "Personal Buyer B" in plan and "Personal Buyer A" not in plan
    assert "effort" in card["raw"] and card["private_actions"] != _pp(_cards(old))[0]["private_actions"]
    assert share.card_message(card, now=NOW, lang=lang) == share.card_message(_pp(_cards(old))[0], now=NOW, lang=lang)
    assert share.digest(old, "powerplay", NOW, lang=lang) == share.digest(current, "powerplay", NOW, lang=lang)
    assert share.powerplay_report(old, now=NOW, lang=lang) == share.powerplay_report(current, now=NOW, lang=lang)
    assert private_views == saved


def test_a_candidate_run_from_an_old_selection_cannot_restore_the_old_personal_plan(
    conn,
    monkeypatch,
    private_views,  # noqa: F811
):
    old, current = private_views
    prefs = strategy.Prefs(power=ALD, target_systems=frozenset({RACE}), squad_systems=frozenset({RACE}))
    assert _pp(_cards(current))[0]["private_actions"]
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, market_selection.REVISION_KEY, "2")
    conn.execute("COMMIT")
    expected = _pp(_cards(strategy.build(conn, RULES, prefs, NOW)))
    data, _constructed = _detail(conn, prefs, old, monkeypatch)
    assert _pp(data["cards"]) == expected
    assert expected[0]["private_actions"] == [] and "effort" not in expected[0]["raw"]


def test_an_unknown_address_keeps_the_existing_none_contract(conn, monkeypatch):
    prefs = _seed(conn, "defense")
    monkeypatch.setattr(strategy, "_context", lambda *_args: pytest.fail("an unknown system has no context"))
    assert strategy.detail(conn, RULES, prefs, 999_999, NOW, view={"sections": []}) is None


def test_first_sheet_matches_global_cards_and_history_with_local_observation_reads(conn):
    prefs = replace(_seed(conn, "defense"), radius_ly=35)
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, HOME, "Public Home", 0, power=ALD, state="Stronghold", progress=0.5, faction=VALE)
    _system(conn, OTHER, "Second supporter", 60, power=ALD, state="Stronghold", progress=0.5)
    _system(conn, RACE, "Shared dependent", 30, power=ALD, state="Exploited", progress=0.02, faction=VALE)
    _system(conn, 777, "Remote expansion", 500, power=ARCHER, state="Exploited", progress=0.01, faction=VALE)
    for address in (HOME, 777):
        _factions(conn, address, [(VALE, 0.84, []), ("Rivale", 0.16, [])])
    for address in (HOME, RACE, 777):
        _sample(conn, address, iso_utc(NOW - timedelta(days=8)), 4500, 1500)
        _sample(conn, address, iso_utc(NOW - timedelta(minutes=20)), 250, 1200)
    conn.commit()
    conn.execute("SAVEPOINT detail_comparison")
    try:
        with strategy.shared_observations(conn, RULES, prefs, NOW):
            global_view = strategy.build(conn, RULES, prefs, NOW)
            expected = {
                address: strategy.detail(conn, RULES, prefs, address, NOW, global_view) for address in (HOME, RACE, 777)
            }
        assert expected[HOME]["dependents"] == []
        assert {item["address"] for item in expected[RACE]["supporters"]} == {HOME, OTHER}
        assert any(card["key"].startswith("bgs:") for card in expected[HOME]["cards"])
        for address in expected:
            statements = []
            conn.set_trace_callback(statements.append)
            try:
                with strategy.shared_observations(conn, RULES, prefs, NOW, address=address):
                    view = strategy.local_card_view(conn, RULES, prefs, address, NOW)
                    assert strategy.detail(conn, RULES, prefs, address, NOW, view) == expected[address]
            finally:
                conn.set_trace_callback(None)
            cycle_reads = [sql for sql in statements if "FROM pp_observations WHERE cycle_id" in sql]
            assert cycle_reads and all(f"system_address = {address}" in sql for sql in cycle_reads)
        with strategy.shared_observations(conn, RULES, prefs, NOW, address=HOME):
            assert strategy.build(conn, RULES, prefs, NOW) == global_view
            assert strategy.detail(conn, RULES, prefs, RACE, NOW, global_view) == expected[RACE]
    finally:
        conn.execute("RELEASE detail_comparison")
