# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Reject old native and entered projections while preserving dated evidence."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from emerit import activity_scenarios, local_activity_present, sheet
from emerit.app import local_activities, present
from emerit.app.system_sheet import SystemSheet
from emerit.rules import load_rules
from tests.test_activity_scenarios import AT, CONTEXT
from tests.test_here_screen import _candidate
from tests.test_local_activities_here import facts


@pytest.mark.parametrize("history", [0, 25])
def test_direct_rerender_clears_an_accepted_scenario_and_all_old_native_rates(history, monkeypatch):
    native = facts()
    native[0]["groups"] = [{"group_id": "rare", "commodity": "tea", "observed_merits_per_hour": history}]
    native[0]["proposal"] = {"group_id": "rare", "merits_per_hour": 999}
    native[1]["historical_reference"]["value"] = 35
    native[1]["current_estimate"]["value"] = 888
    original = deepcopy(native)
    candidate = _candidate()
    evaluations = activity_scenarios.evaluation_packet(
        native, candidate=candidate, rules=load_rules(), at=AT, context=CONTEXT
    )
    evaluations[0]["automatic"] = {
        "stale": False,
        "plan": {"synthetic": True},
        "forecast": {"synthetic": True},
        "merits_per_hour": 999,
    }
    memory = activity_scenarios.ScenarioMemory()
    memory.invalidate(CONTEXT)
    assert memory.admit(
        activity_scenarios.calculate(
            "sell_rare_goods",
            quantity=10,
            assumed_gain=1234,
            total_seconds=600,
            evaluation=evaluations[0],
            entered_at=AT,
        )
    )
    document = sheet.Document(
        "Synthetic",
        "",
        [],
        [
            present.activities_section(candidate, local=native, evaluations=evaluations),
            *local_activity_present.details(native),
        ],
    )
    owner = SimpleNamespace(
        main=SimpleNamespace(_market_strict_verification_required=False),
        _local_consignes_projection=None,
        _scenario_memory=memory,
        _local_activity_evaluations=evaluations,
        _local_activity_data=native,
        _guide_candidate=candidate,
        _documents={},
        _scenario_synthesis=document,
        _scenario_live_context=lambda: (303, *CONTEXT[1:]),
        _current_rare_activity_display=lambda: None,
        _show_facet=lambda *_args: None,
    )
    received = []
    original_section = present.activities_section

    def capture(*args, **kwargs):
        received.append(deepcopy(kwargs["evaluations"]))
        return original_section(*args, **kwargs)

    monkeypatch.setattr(present, "activities_section", capture)
    SystemSheet._render_scenarios(owner)
    assert received[0][0]["automatic"]["forecast"] is None
    assert received[0][0]["automatic"]["plan"] is None
    assert evaluations[0]["automatic"]["forecast"] == {"synthetic": True}
    rendered = sheet.render_text(owner._documents["synthesis"])
    assert all(value not in rendered for value in ("999", "888", "7\u202f404"))
    rows = next(value for kind, value in owner._documents["synthesis"].sections[0].blocks if kind == "table").rows
    assert rows[0][1] == "Aucune proposition actuelle" and rows[1][1] == "≈ 35"
    assert native[0]["groups"][0]["observed_merits_per_hour"] == history
    assert "Repère historique non actualisé" in rendered
    assert memory.context is None and all(item["scenario"] is None for item in memory.overlay(evaluations))
    assert native == original
    SystemSheet._render_scenarios(owner)
    assert sheet.render_text(owner._documents["synthesis"]) == rendered


def test_clearing_current_facts_does_not_mutate_received_historical_evidence():
    native = facts()
    original = deepcopy(native)
    cleared = local_activities.historical_references(native, reason="scenario_context_changed")
    assert native == original
    assert cleared[1]["historical_reference"] == native[1]["historical_reference"]
    assert cleared[1]["current_estimate"]["value"] is None
    assert cleared[1]["detail_data"]["proposals"] == []
    assert cleared[1]["detail_data"]["profiles"]["current"] is None
