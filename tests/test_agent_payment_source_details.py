# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Render received agent-payment provenance without changing local calibration."""

import json
import sys
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from emerit import activity_scenario_present, agent_ship_plan, fleet, sheet, trials
from emerit.app.engine import AppEngine
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.journal.events import RETAINED_EVENTS
from emerit.records import EventRow
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_fleet import outfit
from tests.test_power_kills import _merits, _murder, _scan
from tests.test_trials import _ev

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)


def raw_payments():
    """Two native paid agents in eligible local contexts, before the fixed clock."""
    return [
        _ev("19:30:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="SYNTHETIC"),
        _ev("19:30:01", "LoadGame", FID="F_SYNTHETIC_AGENTS", ShipID=1, Ship="anaconda", GameMode="Solo"),
        _ev("19:30:02", "GameModeChange", GameMode="MainGame"),
        _ev("19:30:03", "Loadout", **outfit(1, name="SYNTHETIC selected agent hull", damage=24)),
        _ev("19:30:04", "Powerplay", Power="Arissa Lavigny-Duval", Merits=1000),
        _ev(
            "19:30:05",
            "Location",
            StarSystem="SYNTHETIC Agent Own",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="Arissa Lavigny-Duval",
            Powers=["Arissa Lavigny-Duval", "Zemina Torval"],
            PowerplayState="Exploited",
            Population=1_000_000,
        ),
        _scan("19:31:00", "Alpha", "Zemina Torval", "Master", "Wanted"),
        _ev(
            "19:31:10",
            "Bounty",
            PilotName="$npc_name_decorate:#name=Alpha;",
            PilotName_Localised="Alpha",
            Target="eagle",
            VictimFaction="Zemina Torval",
            TotalReward=600,
            Rewards=[{"Faction": "SYNTHETIC Local Faction", "Reward": 600}],
        ),
        _merits("19:31:11", 311, 1311),
        _ev(
            "19:32:00",
            "FSDJump",
            StarSystem="SYNTHETIC Agent Rival",
            SystemAddress=902,
            StarPos=[9.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Arissa Lavigny-Duval", "Li Yong-Rui"],
            PowerplayState="Exploited",
            Population=2_000_000,
        ),
        _scan("19:33:00", "Beta", "Li Yong-Rui", "Master", "Enemy"),
        _murder("19:33:10", "Beta"),
        _merits("19:33:11", 38, 1349),
        _merits("19:33:13", 442, 1791),
    ]


@pytest.fixture
def native_agent_book(tmp_path, monkeypatch):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return NOW.replace(tzinfo=None)

    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    journal_dir = tmp_path / "synthetic_journals"
    journal_dir.mkdir()
    settings = Settings(
        journal_dir=journal_dir,
        data_dir=tmp_path / "data",
        power="Arissa Lavigny-Duval",
        reference_system="SYNTHETIC Agent Rival",
        journal_backfill=True,
        offline_mode=True,
        eddn_enabled=False,
        jobs_enabled=False,
        update_check=False,
    )
    events = raw_payments()
    write_journal(journal_dir, "Journal.2026-09-14T193000.01.log", events)
    assert run_backfill(settings) == 0
    rules = load_rules()
    connection = db.connect(settings.db_path)
    try:
        trials.rebuild(connection, settings, rules)
        rows = [dict(row) for row in connection.execute("SELECT * FROM journal_events ORDER BY event_id")]
        assert [row["event"] for row in rows] == [
            event["event"] for event in events if event["event"] in RETAINED_EVENTS
        ]
        selected = fleet.load(connection, rules, now=NOW)["selected"]
        assert selected["status"] == "received" and selected["selection_key"][2] == 1
        yield {"settings": settings, "rules": rules, "rows": rows, "selected": selected, "conn": connection}
    finally:
        connection.close()


def detail(plan):
    section = sheet.Section("Synthetic agent detail")
    activity_scenario_present._plan_details("power_kills", plan, section)
    return section, "\n".join(text for _kind, text in section.blocks)


def test_native_paid_sources_reach_the_existing_evaluation_detail(native_agent_book):
    book = native_agent_book
    fields = (
        "line_no",
        "byte_offset",
        "timestamp",
        "event",
        "system_address",
        "star_system",
        "market_id",
        "body_id",
        "payload",
        "commander_scope",
        "fleet_ship_id",
    )
    rows = [EventRow(**{key: row[key] for key in fields}) for row in book["rows"]]
    engine = AppEngine(book["settings"], enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        engine.live.feed_rows(rows)
        engine._on_fleet_committed(rows)
        engine._job_role_context()
        ids = {row["event"]: row["event_id"] for row in book["rows"] if row["event"] in {"Bounty", "CommitCrime"}}
        for address, name, event, gain in (
            (900, "SYNTHETIC Agent Own", "Bounty", 311),
            (902, "SYNTHETIC Agent Rival", "CommitCrime", 480),
        ):
            guide = engine.guide(address, name, allow_enrichment=False)
            evaluation = next(
                item for item in guide["local_activity_evaluations"] if item["activity_key"] == "power_kills"
            )
            plan = evaluation["automatic"]["plan"]
            original = deepcopy(evaluation)
            rendered = "\n".join(
                text for section in activity_scenario_present.details([evaluation]) for _kind, text in section.blocks
            )
            source = plan["unit_sources"][0]
            assert source["event_id"] == ids[event] and source["merits"] == gain
            assert plan["law_source"] in rendered and f"entrée de journal {ids[event]}" in rendered
            assert f"{gain} mérites" in rendered and "Paiements affichés : 1 sur 1 retenus." in rendered
            if event == "CommitCrime":
                assert source["merits_event_id"] is None
                assert "référence de mérites indisponible dans ces relevés" in rendered
            else:
                payment = next(
                    row
                    for row in book["rows"]
                    if row["event"] == "PowerplayMerits" and json.loads(row["payload"])["MeritsGained"] == gain
                )
                assert source["merits_event_id"] == payment["event_id"]
                assert f"référence de mérites {payment['event_id']}" in rendered
            assert evaluation == original
            assert plan["merits_per_hour"] is plan["kills_per_hour"] is plan["duration_seconds"] is None
    finally:
        engine.stop()


def received_plan(book):
    return agent_ship_plan.load(
        book["conn"],
        book["rules"],
        now=NOW,
        system_address=900,
        selected=book["selected"],
        candidate={
            "pp_activity": "reinforcement",
            "controlling_power": "Arissa Lavigny-Duval",
            "powerplay_state": "Exploited",
            "population": 1_000_000,
        },
    )


@pytest.mark.parametrize("count", [0, 1, 3, 4, 128])
def test_preview_counts_and_order_do_not_truncate_the_received_plan(native_agent_book, count):
    plan = received_plan(native_agent_book)
    source = plan["unit_sources"][0]
    plan["unit_sources"] = [
        {**source, "event_id": 10_000 + index, "merits_event_id": 20_000 + index} for index in range(count)
    ]
    original = deepcopy(plan)
    _section, text = detail(plan)
    shown = min(count, 3)
    assert f"Paiements affichés : {shown} sur {count} retenus." in text
    assert text.count("entrée de journal ") == shown
    for index in range(shown):
        assert f"entrée de journal {10_000 + index}" in text
    assert "entrée de journal 10003" not in text
    if count > 3:
        assert f"{count - 3} autre" in text
    assert "Le calcul utilise tous les paiements retenus." in text
    assert plan == original


def test_rank_measurement_scope_is_the_rule_not_the_local_sample(native_agent_book):
    plan = received_plan(native_agent_book)
    assert {source["rank"] for source in plan["unit_sources"]} == {"Master"}
    section, _text = detail(plan)
    expert = next(text for _kind, text in section.blocks if "Expert" in text and "Gain conditionnel" in text)
    harmless = next(text for _kind, text in section.blocks if "Gain conditionnel" in text and "Gain extrapolé" in text)
    assert "Rang couvert par les mesures documentées de la règle" in expert
    assert "Gain extrapolé selon la règle" in harmless


def test_source_prose_and_references_are_escaped_once_by_the_document_renderer(native_agent_book):
    plan = received_plan(native_agent_book)
    plan["law_source"] = '<img src="untrusted"> & rule'
    plan["unit_sources"][0].update(event_id="<event>", merits_event_id="<merits>")
    original = deepcopy(plan)
    section, text = detail(plan)
    document = sheet.Document("Synthetic", "", [], [section])
    rendered = sheet.render_html_doc(document)
    assert '<img src="untrusted"> & rule' in text
    assert "&lt;img src=&quot;untrusted&quot;&gt; &amp; rule" in rendered
    assert "&lt;event&gt;" in rendered and "&lt;merits&gt;" in rendered
    assert "&amp;lt;event" not in rendered and '<img src="untrusted">' not in rendered
    assert plan == original
