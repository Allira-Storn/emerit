# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise the native guide-to-Here path without changing ranking semantics."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import timedelta
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest

from emerit import combat, i18n, local_activity_present, sheet
from emerit.app import local_activities, present
from emerit.app.engine import AppEngine
from emerit.app.system_sheet import SystemSheet
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_combat import POWER, START, ZONE, common, row, run, sequence
from tests.test_here_screen import _bounty, _candidate


def facts():
    data = run(
        [
            *common(),
            row(0, "SupercruiseDestinationDrop", Type=ZONE),
            row(5, "FactionKillBond", Reward=250),
            row(6, "PowerplayMerits", Power=POWER, MeritsGained=15, TotalMerits=115),
            row(30, "SupercruiseEntry"),
        ],
        end=80,
    )
    local = combat.local_estimate(data, system_address=100, power=POWER)
    local["detail_data"] = data
    return [
        {"activity_key": "sell_rare_goods", "groups": [], "proposal": {}, "power": POWER, "system_address": 100},
        local,
    ]


def test_native_engine_guide_proposes_cz_without_mining_or_population(settings, conn):
    events = sequence(
        *common(),
        row(0, "SupercruiseDestinationDrop", Type=ZONE),
        row(5, "FactionKillBond", Reward=250),
        row(6, "PowerplayMerits", Power=POWER, MeritsGained=15, TotalMerits=115),
        row(30, "SupercruiseEntry"),
    )
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        file_id = repo.ensure_journal_file(conn, "Journal.synthetic.log")
        for event in events:
            conn.execute(
                "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at,system_address)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    file_id,
                    event["event_id"],
                    0,
                    event["timestamp"],
                    event["event"],
                    json.dumps(event["payload"]),
                    START.isoformat(),
                    100,
                ),
            )
        repo.upsert_system(conn, 100, "Synthetic Alpha", 0, 0, 0, START.isoformat())
        repo.set_meta(conn, "retention_signature", RETENTION_SIGNATURE)
    moment = START + timedelta(seconds=80)
    engine = AppEngine(settings, enable_eddn=False, enable_journal=False, clock=lambda: moment)
    try:
        before = conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0]
        change_count = conn.total_changes
        guide = engine.guide(100, "Synthetic Alpha", allow_enrichment=False)
        assert [item["activity_key"] for item in guide["local_activities"]] == ["sell_rare_goods", "powerplay_cz"]
        assert [item["activity_key"] for item in guide["local_activity_evaluations"]] == [
            "sell_rare_goods",
            "powerplay_cz",
            "power_kills",
        ]
        estimate = guide["local_activities"][1]
        assert estimate["historical_reference"]["value"] == 1800
        assert guide["candidate"]["population"] is None
        document = present.synthesis(guide, None, load_rules())
        assert "Équipements observés" not in sheet.render_text(document)
        section = next(section for section in document.sections if section.key == "activities")
        table = next(payload for kind, payload in section.blocks if kind == "table")
        assert table.rows[1][1] == "Cadence inconnue"
        assert "1\u202f800" in table.rows[1][3] and "Repère historique" in table.rows[1][3]
        assert "1800" not in str(guide["candidate"]["activity_scores"])
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == before
        assert conn.total_changes == change_count
    finally:
        engine.stop()


def test_native_rare_sales_reach_the_canonical_here_activity_table(settings, conn):
    from tests.test_rare_local import ADDRESS, NOW, persist, route

    persist(conn, route())
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "retention_signature", RETENTION_SIGNATURE)
    engine = AppEngine(settings, enable_eddn=False, enable_journal=False, clock=lambda: NOW)
    try:
        guide = engine.guide(ADDRESS, "Synthetic Destination", allow_enrichment=False)
        local = guide["local_activities"][0]
        assert local["groups"][0]["observed_merits_per_hour"] == 960
        document = present.synthesis(guide, None, load_rules())
        section = next(s for s in document.sections if s.key == "activities")
        table = next(value for kind, value in section.blocks if kind == "table")
        assert len(table.rows) == 3
        assert table.rows[0][1] == "Cadence inconnue"
        assert "960" in table.rows[0][3]
        assert "3 ventes" in table.rows[0][3] and "2 boucles complètes" in table.rows[0][3]
        text = sheet.render_text(document)
        assert "08/10/2026" in text and "Trajets, attente" in text
        assert local["groups"][0]["quantity"] == 20
        assert local["proposal"].get("quantity") is None
        assert local["proposal"].get("merits_per_hour") is None
        previous_language = i18n.current()
        try:
            assert i18n.install("en") == "en"
            english_document = present.synthesis(guide, None, load_rules())
            english_section = next(s for s in english_document.sections if s.key == "activities")
            english_table = next(value for kind, value in english_section.blocks if kind == "table")
            assert english_section.title == "Activities here"
            assert english_table.columns == (
                "Activity",
                "Estimate",
                "Type and effort",
                "Conditions and source of the figure",
            )
            detail = next(s for s in english_document.sections if s.key == "activities:local")
            headers = [value.columns for kind, value in detail.blocks if kind == "table"]
            assert len(headers) == 3
            assert headers[0][0] == "Commodity" and headers[1][0] == "Sale · date"
            assert headers[2][0] == "Sales: start → end"
            html = present.facet_html(present.here_facets({"synthesis": english_document})["todo"], "todo")
            assert "Estimate" in html and "Conditions and source of the figure" in html
        finally:
            i18n.install(previous_language)
    finally:
        engine.stop()


@pytest.mark.parametrize("exclusion", [None, "mining excluded"])
def test_local_rows_are_first_and_survive_mining_exclusion(exclusion):
    candidate = _candidate(**_bounty())
    original = deepcopy(candidate)
    section = present.activities_section(candidate, exclusion, local=facts())
    tables = [payload for kind, payload in section.blocks if kind == "table"]
    assert len(tables[0].rows) == 2
    assert tables[0].rows[0][1] == "Aucune proposition actuelle"
    assert tables[0].rows[1][1] == "≈ 1\u202f800"
    assert len(tables) == (1 if exclusion else 2)
    assert candidate == original
    notes = [payload for kind, payload in section.blocks if kind == "note"]
    assert any("première ligne cochée" in note for note in notes) is (exclusion is None)


def test_no_candidate_still_has_real_todo_content_and_native_detail_anchor():
    document = present.synthesis({"local_activities": facts()}, None, load_rules())
    assert document.facts == []
    facet = present.here_facets({"synthesis": document, "sheet": None, "cards": None})["todo"]
    rendered = present.facet_html(facet, "todo")
    assert 'href="#activities:local"' in rendered
    assert 'name="activities:local"' in rendered
    assert "1\u202f800" in sheet.render_text(facet)


def test_local_references_do_not_change_verdict_banner_or_legacy_scores():
    candidate = _candidate(**_bounty())
    base = {"candidate": candidate}
    before = deepcopy(base)
    with_local = {**base, "local_activities": facts()}
    assert present.here_banner(base, None, load_rules()) == present.here_banner(with_local, None, load_rules())
    assert present.guide_verdict(base, None, load_rules()) == present.guide_verdict(with_local, None, load_rules())
    assert base == before


def test_numeric_zero_and_unknown_are_distinct_and_known_difference_keeps_history():
    local = facts()
    combat_fact = local[1]
    combat_fact["historical_reference"]["value"] = 0
    combat_fact["current_estimate"]["value"] = None
    combat_fact["current_estimate"]["context_fit"] = "different"
    rows = local_activity_present.rows(local)
    assert rows[1][1] == "≈ 0"
    assert "Repère historique" in rows[1][3] and "Conditions incompatibles" in rows[1][3]
    combat_fact["historical_reference"]["value"] = None
    assert local_activity_present.rows(local)[1][1] == "Cadence inconnue"


def test_rare_lot_measurement_is_not_an_hourly_rate():
    local = facts()
    local[0]["groups"] = [
        {
            "group_id": "synthetic",
            "lot_count": 2,
            "cycle_count": 0,
            "observed_merits_per_lot": 750,
            "observed_merits_per_ton": 30,
            "quantity": 25,
            "last_at": START.isoformat(),
            "limitations": ["rarity_unknown"],
        }
    ]
    row = local_activity_present.rows(local)[0]
    assert row[1] == "Aucune proposition actuelle"
    assert "750 mérites/lot" in row[3] and "30,0 mérites/t" in row[3]
    assert "Rareté non établie" in row[3]


def test_reader_failure_retains_only_same_system_and_power_history():
    previous = facts()
    previous[1]["current_estimate"]["value"] = 1800
    failed = [
        {"activity_key": "powerplay_cz", "system_address": 100, "power": POWER, "reason_codes": ["reader_failed"]}
    ]
    original = deepcopy(previous)
    retained = local_activities.retain_references(failed, previous)
    assert retained[0]["historical_reference"]["value"] == 1800
    assert retained[0]["current_estimate"]["value"] is None
    assert previous == original
    assert retained[0]["detail_data"]["proposals"] == []
    assert retained[0]["detail_data"]["profiles"]["current"] is None
    rendered = sheet.render_text(
        sheet.Document("synthetic", "", [], local_activity_present.details([previous[0], retained[0]]))
    )
    assert "Proposition locale" not in rendered and "Repère comparable" not in rendered
    failed[0]["system_address"] = 101
    assert local_activities.retain_references(failed, previous) == failed


def test_rare_failure_keeps_the_selected_historical_group_identity():
    previous = facts()
    previous[0]["groups"] = [
        {"group_id": "first", "observed_merits_per_hour": 99},
        {"group_id": "selected", "observed_merits_per_hour": 800},
    ]
    previous[0]["proposal"] = {"group_id": "selected", "merits_per_hour": 800}
    failed = [
        {"activity_key": "sell_rare_goods", "system_address": 100, "power": POWER, "reason_codes": ["reader_failed"]}
    ]
    retained = local_activities.retain_references(failed, previous)
    assert retained[0]["proposal"]["group_id"] == "selected"
    assert retained[0]["proposal"]["merits_per_hour"] is None
    assert local_activity_present.rows([retained[0], previous[1]])[0][1] == "Aucune proposition actuelle"
    assert retained[0]["groups"][1]["observed_merits_per_hour"] == 800
    failed[0]["system_address"] = 100
    failed[0]["power"] = "different"
    assert local_activities.retain_references(failed, previous) == failed


def test_failed_reader_does_not_keep_old_current_context_incompatibility():
    previous = facts()
    previous[1]["eligibility"] = "unavailable"
    previous[1]["reason_codes"] += ["no_offensive_weapons", "known_context_difference"]
    previous[1]["current_estimate"]["context_fit"] = "different"
    failed = [
        {"activity_key": "powerplay_cz", "system_address": 100, "power": POWER, "reason_codes": ["reader_failed"]}
    ]
    retained = local_activities.retain_references(failed, previous)
    rendered = local_activity_present.rows([previous[0], retained[0]])[1][3]
    assert "Conditions incompatibles" not in rendered and "n'a pas d'arme offensive" not in rendered
    assert "Lecture locale impossible" in rendered
    assert retained[0]["historical_reference"]["value"] == 1800


@pytest.mark.parametrize("reader", [combat.load, local_activities.rare_local.load])
def test_departed_history_releases_its_snapshot_and_the_next_read_succeeds(conn, reader):
    from emerit.app.navigation_trace import ReadCancelled
    from tests.test_rare_local import ADDRESS, NOW, persist, route

    persist(conn, route())

    def left():
        raise ReadCancelled

    options = {"power": POWER, "now": NOW, "system_address": ADDRESS}
    with pytest.raises(ReadCancelled):
        reader(conn, load_rules(), **options, checkpoint=left)
    assert not conn.in_transaction
    assert reader(conn, load_rules(), **options)


def test_each_reader_failure_keeps_both_rows_without_a_write(conn, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("synthetic invalid payload")

    monkeypatch.setattr(local_activities.rare_local, "load", fail)
    monkeypatch.setattr(local_activities.combat, "load", fail)
    before = conn.total_changes
    data = local_activities.load(
        conn, load_rules(), now=START, power=POWER, system_address=100, current={}, candidate={}
    )
    assert len(local_activity_present.rows(data)) == 2
    assert all(item["reason_codes"] == ["reader_failed"] for item in data)
    assert conn.total_changes == before


@pytest.mark.parametrize(
    "change", [{"ship": "new ship"}, {"hold": {"synthetic": 1}}, {"activity_context_revision": 2}, {}]
)
def test_in_flight_ship_cargo_and_power_changes_do_not_admit_old_reply(change):
    state = {"ship": "old ship", "hold": {}}
    key = (True, None, None, (), None, None, False)
    current_power = POWER if change else "another power"
    invalidations = []
    epoch = "synthetic-current-epoch"
    engine = SimpleNamespace(
        clock=lambda: START,
        power=current_power,
        live=SimpleNamespace(snapshot=lambda now: {**state, **change}),
        ranking_epoch=lambda: epoch,
    )
    engine.ranking_epoch_matches = MethodType(AppEngine.ranking_epoch_matches, engine)
    view = SimpleNamespace(
        main=SimpleNamespace(sheet_cache=None, _market_strict_verification_required=False),
        _guide_key=lambda: key,
        _guide_stale=False,
        _retire_mining_quotes=Mock(),
        _invalidate_changed_scenarios=lambda: invalidations.append(True),
        engine=engine,
    )
    payload = {"key": key, "local_context_stamp": local_activities.context_stamp(state, POWER), "ranking_epoch": epoch}
    SystemSheet._apply_guide(view, {**payload, "ranking_epoch": "synthetic-stale-epoch"})
    assert view._guide_stale and invalidations == []
    view._retire_mining_quotes.assert_called_once_with(expired=True)
    view._guide_stale = False
    SystemSheet._apply_guide(view, payload)
    assert view._guide_stale
    assert invalidations == [True]
    assert view._retire_mining_quotes.call_count == 2


@pytest.mark.parametrize("event", ["Loadout", "Synthesis", "WingJoin", "LaunchFighter", "GameModeChange"])
def test_same_hull_equipment_and_context_changes_advance_revision(settings, event):
    from emerit.app.live import LiveTracker

    live = LiveTracker(settings, load_rules(), clock=lambda: START)
    before = live.snapshot(START)["activity_context_revision"]
    live.feed_events([{"timestamp": START.isoformat(), "event": event, "Ship": "same hull", "ShipID": 4}])
    assert live.snapshot(START)["activity_context_revision"] == before + 1


def test_reward_events_do_not_starve_pending_local_activity_calculation(settings):
    from emerit.app.live import LiveTracker

    live = LiveTracker(settings, load_rules(), clock=lambda: START)
    before = live.snapshot(START)["activity_context_revision"]
    live.feed_events(
        [{"timestamp": START.isoformat(), "event": event} for event in ("FactionKillBond", "PowerplayMerits", "Bounty")]
    )
    assert live.snapshot(START)["activity_context_revision"] == before
