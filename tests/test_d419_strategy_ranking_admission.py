# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""A strategy may use a ranking only when its caller admits that same head."""

from emerit import market_selection, strategy
from emerit.storage import repo
from tests.test_strategy import ALD, NOW, RACE, RULES, _at, _cards, _prefs, _universe, french


def test_unadmitted_ranking_cannot_supply_strategy_effort_or_mining_plan(settings):
    conn = _universe(settings)
    try:
        with repo.candidate_write_transaction(conn):
            run_id = repo.insert_candidate_run(
                conn,
                generated_at=_at(3),
                power=ALD,
                mode="acquisition",
                reference_system="Maison",
                parameters={market_selection.PARAMETER: market_selection.load(conn).stamp},
                candidate_count=1,
            )
            repo.insert_candidate(
                conn,
                run_id,
                1,
                {
                    "system_address": RACE,
                    "system_name": "Course",
                    "status": "à vérifier",
                    "best_commodity": "thortveitite",
                    "evidence": {
                        "pp_activity": "acquisition",
                        "activity_scores": [{"key": "sell_mined_resources", "merits_per_hour": 40390.8}],
                        "chosen_activities": ["sell_mined_resources"],
                        "best_activity": "sell_mined_resources",
                        "merits_per_hour_est": 40390.8,
                    },
                },
            )
        prefs = _prefs(conn)
        sql: list[str] = []
        conn.set_trace_callback(sql.append)
        try:
            excluded = strategy.build(conn, RULES, prefs, NOW)
            wrong_head = strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=run_id + 1)
            boolean_head = strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=True)
        finally:
            conn.set_trace_callback(None)
        # An unavailable projection is not allowed to consult candidate scores.
        assert not any(" from candidates " in statement.lower() for statement in sql)
        admitted = strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=run_id)
        for result in (excluded, wrong_head, boolean_head):
            card = french(_cards(result, "acquire_now")["Course"])
            assert "Effort" not in dict(card["metrics"])
            assert not any("40390" in action for action in strategy.local_actions(card))
            assert result["market_selection_pending"]
        card = french(_cards(admitted, "acquire_now")["Course"])
        assert "Effort" in dict(card["metrics"])
        assert not admitted["market_selection_pending"]
        without = french(_cards(excluded, "acquire_now")["Course"])
        assert without["address"] == card["address"]
        assert without["section"] == card["section"]
        assert without["actions"] == card["actions"]

        # A freshly rebuilt detail keeps its independent system facts while
        # requiring the same admission before restoring its private effort.
        detail_none = strategy.detail(conn, RULES, prefs, RACE, NOW, view=excluded)
        detail_wrong = strategy.detail(conn, RULES, prefs, RACE, NOW, view=excluded, admitted_ranking_run=run_id + 1)
        detail_admitted = strategy.detail(conn, RULES, prefs, RACE, NOW, view=excluded, admitted_ranking_run=run_id)
        for result in (detail_none, detail_wrong, detail_admitted):
            assert result is not None and result["address"] == RACE and result["name"] == "Course"
        for result in (detail_none, detail_wrong):
            assert all("Effort" not in dict(french(item)["metrics"]) for item in result["cards"])
        assert any("Effort" in dict(french(item)["metrics"]) for item in detail_admitted["cards"])
    finally:
        conn.close()
