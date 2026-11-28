# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Personal candidate plans remain local, independently of whether any market was excluded."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from emerit import alerts, i18n, market_selection, share, sheet, strategy
from emerit.app.card_view import card_lines
from emerit.config import Settings
from emerit.msg import Msg, say
from emerit.storage import repo
from tests.test_strategy import NOW, RULES, _at, _system

POWER = "Arissa Lavigny-Duval"
HOME, RACE = 501, 502


def _candidate(conn: sqlite3.Connection, *, changed: bool) -> None:
    with repo.candidate_write_transaction(conn):
        repo.set_meta(
            conn, market_selection.META_KEY, market_selection.dump_excluded({RACE: {6001}}) if changed else "{}"
        )
        repo.set_meta(conn, market_selection.REVISION_KEY, "1" if changed else "0")
    selection = market_selection.load(conn)
    rate = 8765.4 if changed else 40_390.8
    run_id = repo.insert_candidate_run(
        conn,
        generated_at=_at(0),
        power=POWER,
        mode="acquisition",
        reference_system="Public Home",
        parameters={market_selection.PARAMETER: selection.stamp},
        candidate_count=1,
    )
    evidence = {
        "pp_activity": "acquisition",
        "activity_scores": [{"key": "sell_mined_resources", "merits_per_hour": rate}],
        "chosen_activities": ["sell_mined_resources"],
        "best_activity": "sell_mined_resources",
        "merits_per_hour_est": rate,
        "score_confidence": "B",
        "best_method": "planetary",
        "site_label": "Personal Body B" if changed else "Personal Body A",
        "acquisition_source": {"name": "Personal Support B" if changed else "Personal Support A"},
        "market_selection": selection.facts(conn, RACE),
    }
    repo.insert_candidate(
        conn,
        run_id,
        1,
        {
            "system_address": RACE,
            "system_name": "Public Race",
            "status": "à vérifier",
            "best_commodity": "thortveitite",
            "best_station": "Personal Buyer B" if changed else "Personal Buyer A",
            "evidence": evidence,
        },
    )


@pytest.fixture
def private_views(conn: sqlite3.Connection, settings: Settings) -> tuple[dict[str, Any], dict[str, Any]]:
    conn.execute("BEGIN IMMEDIATE")
    _system(conn, HOME, "Public Home", 0, power=POWER, state="Stronghold", progress=-0.02)
    _system(
        conn,
        RACE,
        "Public Race",
        15,
        conflict=[
            {"Power": POWER, "ConflictProgress": 1.1},
            {"Power": "Aisling Duval", "ConflictProgress": 0.95},
        ],
    )
    repo.set_strategy_target(conn, "squad", str(RACE), "Public Race", _at(1), system_address=RACE)
    conn.execute("COMMIT")
    prefs = strategy.Prefs(power=POWER, target_systems=frozenset({RACE}), squad_systems=frozenset({RACE}))
    _candidate(conn, changed=False)
    first = strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=repo.latest_candidate_run(conn)["run_id"])
    _candidate(conn, changed=True)
    second = strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=repo.latest_candidate_run(conn)["run_id"])
    assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    return first, second


def _race(view: dict[str, Any]) -> dict[str, Any]:
    return next(card for section in view["sections"] for card in section["cards"] if card["address"] == RACE)


def test_private_actions_round_trip_without_entering_public_actions() -> None:
    card = strategy.Card(
        key="x",
        section="acquire_now",
        address=RACE,
        name="Public Race",
        severity="high",
        priority=1,
        headline=Msg("Constat public"),
        actions=[Msg("Consigne publique")],
        private_actions=[Msg("Consigne privée")],
    )
    data = card.as_dict()
    assert strategy.local_actions(data) == strategy.local_actions(card)
    assert strategy.public_actions(data) == strategy.public_actions(card) == card.actions
    assert data["private_actions"] == card.private_actions
    assert [say(action) for action in strategy.local_actions(data)] == ["Consigne privée", "Consigne publique"]
    legacy = {"actions": card.actions}
    assert strategy.local_actions(legacy) == strategy.public_actions(legacy) == card.actions


@pytest.mark.parametrize("code", ["fr", "en"])
def test_local_card_table_document_and_target_keep_each_personal_plan(
    private_views: tuple[dict[str, Any], dict[str, Any]], code: str
) -> None:
    lang = i18n.lang(code)
    for view, suffix in zip(private_views, ("A", "B"), strict=True):
        card = _race(view)
        assert len(card["private_actions"]) == 1
        plan = say(strategy.local_actions(card)[0], lang, code)
        assert "Personal Buyer " + suffix in plan
        assert "Personal Support " + suffix in plan
        assert "Personal Body " + suffix in plan
        assert card["actions"] == strategy.public_actions(card)
        lines = card_lines(card, stale_hours=72, lang=lang, code=code)
        assert lines.action == plan
        sections = strategy.card_sections([card], lang, code)
        text = sheet.render_text(sheet.Document(name="Local", status="", facts=[], sections=sections))
        assert plan in text
        table = strategy.section_table(view, "acquire_now")
        assert plan in [say(cell[0], lang, code) for row in table["rows"] for cell in row["cells"]]
        target = next(target for target in view["targets"] if target["address"] == RACE)
        assert say(target["action"], lang, code) == plan


@pytest.mark.parametrize("code", ["fr", "en"])
def test_public_card_digest_report_and_alert_ignore_personal_plan_and_choice(
    private_views: tuple[dict[str, Any], dict[str, Any]], code: str
) -> None:
    lang = i18n.lang(code)
    first, second = private_views
    cards = [_race(view) for view in private_views]
    assert cards[0]["private_actions"] != cards[1]["private_actions"]
    assert cards[0]["actions"] == cards[1]["actions"]
    assert [(section["key"], [card["address"] for card in section["cards"]]) for section in first["sections"]] == [
        (section["key"], [card["address"] for card in section["cards"]]) for section in second["sections"]
    ]
    payload_pairs = [
        [share.card_message(card, now=NOW, lang=lang) for card in cards],
        [share.digest(view, "powerplay", NOW, lang=lang) for view in private_views],
        [share.powerplay_report(view, now=NOW, lang=lang) for view in private_views],
        [
            share.defense_alert([{**card, "reason": "nouvelle"}], view, NOW, lang=lang)
            for card, view in zip(cards, private_views, strict=True)
        ],
    ]
    for before, after in payload_pairs:
        assert before == after
        text = json.dumps(before, ensure_ascii=False)
        for marker in ("Personal Buyer", "Personal Support", "Personal Body", "market_selection", "private_actions"):
            assert marker not in text


@pytest.mark.parametrize("code", ["fr", "en"])
def test_alert_message_reads_only_public_actions_after_its_card_snapshot_is_copied(
    private_views: tuple[dict[str, Any], dict[str, Any]], code: str
) -> None:
    lang = i18n.lang(code)
    payloads = []
    for view in private_views:
        card = _race(view)
        alert = alerts.Alert(
            key=str(RACE),
            address=RACE,
            label="Public Race",
            headline=str(card["headline"]),
            level=2,
            cycle=view["cycle"]["cycle"],
            data={**card, "reason": "nouvelle"},
        )
        snapshot = alerts.Snapshot(view=view, pp_view=view, tick_rows=[], faction_rows=[], approaches=[])
        payloads.append(alerts.alert_message("powerplay", [alert], snapshot, NOW, lang=lang))
    assert payloads[0] == payloads[1]
    assert "Personal Buyer" not in json.dumps(payloads, ensure_ascii=False)
