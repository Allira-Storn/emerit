# SPDX-License-Identifier: GPL-3.0-or-later
"""Coherent synthetic ship/market reads and session-only loop admission."""

import pytest

from emerit import fleet, market_selection, rare_ship_plan
from emerit.app import engine as engine_module
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.test_fleet import add, outfit
from tests.test_rare_ship_plan import AT, NOW, fixture, selected
from tests.test_ship_roles_engine import owner as owner


def test_reader_attaches_two_port_evidence_without_rewriting_old_offer_fields(conn):
    fixture(conn)
    result = rare_ship_plan.load(
        conn,
        load_rules(),
        now=NOW,
        system_address=1,
        selected=selected(is_current=True, cargo_qualified=True, free_capacity=3, cargo_count=17, cargo_at=AT),
        candidate={"pp_activity": "reinforcement", "controlling_power": "Arissa Lavigny-Duval"},
    )
    proposal = result["proposals"][0]
    circuit = proposal["circuit"]
    assert proposal["quantity"] == circuit["quantity"] == 3
    assert proposal["distance_ly"] == 120 and circuit["total_distance_ly"] == 240
    assert [leg["cargo_load"] for leg in circuit["legs"]] == [17, 20]
    assert circuit["closing_load"] == 17
    assert circuit["source_context"]["cargo_at"] == AT
    assert circuit["base"]["system_address"] == 1 and circuit["buy_port"]["market_id"] == 11
    assert circuit["evidence"]["rarity"]["sha256s"] == proposal["rarity_sha256s"]
    quote = conn.execute("SELECT obs_id,source FROM market_observations WHERE market_id=11 AND is_latest=1").fetchone()
    assert circuit["evidence"]["purchase_quote"]["source"] == quote["source"]
    assert circuit["evidence"]["purchase_quote"]["observation_id"] == quote["obs_id"]


@pytest.mark.parametrize("current,qualified", [(True, False), (False, False)])
def test_current_unknown_hold_is_distinct_from_other_ship_future_empty_scenario(conn, current, qualified):
    from tests.test_rare_ship_plan import run

    fixture(conn)
    circuit = run(conn, selected(is_current=current, cargo_qualified=qualified))["proposals"][0]["circuit"]
    assert circuit["quantity"] == (None if current else 20)
    assert circuit["source_context"]["scenario"] == ("unknown_current_hold" if current else "empty_hold_assumption")
    assert circuit["legs"][0]["cargo_load"] == (None if current else 0)


@pytest.mark.parametrize("market,address", [(10, 1), (11, 2)])
def test_market_choices_and_known_closure_exclude_both_ports(conn, market, address):
    from tests.test_rare_ship_plan import CANDIDATE, RULES

    fixture(conn)
    selection = market_selection.Snapshot({address: frozenset({market})}, revision=2)
    result = rare_ship_plan.load(
        conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE, selection=selection
    )
    assert result["proposals"] == []
    conn.execute("UPDATE stations SET status='UnderRepairs',status_at=? WHERE market_id=?", (AT, market))
    result = rare_ship_plan.load(conn, RULES, now=NOW, system_address=1, selected=selected(), candidate=CANDIDATE)
    assert result["proposals"] == []


def _prepare(owner):
    engine, settings, requests = owner
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        fixture(conn)
        conn.execute(
            "UPDATE systems SET controlling_power=?,powerplay_state='Fortified' WHERE system_address=1",
            (settings.power,),
        )
        conn.execute("COMMIT")
        rows = add(
            conn,
            [
                ("LoadGame", {"ShipID": 1}),
                ("GameModeChange", {"GameMode": "MainGame"}),
                ("Loadout", outfit(capacity=20)),
                ("Location", {"StarSystem": "Target", "SystemAddress": 1}),
                ("Cargo", {"Vessel": "Ship", "Count": 17, "Inventory": [{"Name": "gold", "Count": 17}]}),
            ],
        )
    finally:
        conn.close()
    engine.live.feed_rows(rows)
    engine._on_fleet_committed(rows)
    return engine, settings, requests


def _read(engine):
    return engine.rare_circuit_plan(1, request=("synthetic", 1, 7), context_stamp=engine.rare_circuit_context_stamp)


def test_worker_uses_observed_power_for_acquisition_and_rechecks_hostile_state(owner):
    engine, settings, _requests = _prepare(owner)

    def update(state, controlling_power, powers, conflict):
        connection = db.connect(settings.db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE systems SET powerplay_state=?, controlling_power=?, powers=?, conflict_progress=? "
                "WHERE system_address=1",
                (state, controlling_power, powers, conflict),
            )
            connection.execute("COMMIT")
        finally:
            connection.close()

    update("Unoccupied", None, None, None)
    unknown = _read(engine)["plan"]
    assert unknown["status"] == "unknown" and unknown["proposals"] == []
    update("Unoccupied", None, '["Edmund Mahon"]', None)
    unavailable = _read(engine)["plan"]
    assert unavailable["status"] == "ineligible" and unavailable["proposals"] == []
    update("Unoccupied", None, None, '[{"Power":"Arissa Lavigny-Duval"}]')
    assert _read(engine)["plan"]["proposals"]
    update("Exploited", "Edmund Mahon", None, None)
    hostile = _read(engine)["plan"]
    assert hostile["status"] == "ineligible" and hostile["proposals"] == []
    update("Fortified", settings.power, None, None)
    assert _read(engine)["plan"]["proposals"]


def test_worker_receives_session_cargo_without_reading_or_admitting_a_role_book(owner):
    engine, settings, requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        repo.set_meta(conn, "ui:ship_roles", '{"version":999}')
    finally:
        conn.close()
    before = tuple(requests)
    assert engine.role_snapshot() is None
    result = _read(engine)
    assert result["request"] == ("synthetic", 1, 7)
    assert result["context_stamp"] == engine.rare_circuit_context_stamp
    circuit = result["plan"]["proposals"][0]["circuit"]
    assert circuit["quantity"] == 3 and [leg["cargo_load"] for leg in circuit["legs"]] == [17, 20]
    assert circuit["source_context"]["scenario"] == "received_cargo"
    assert circuit["source_context"]["cargo_at"]
    assert tuple(requests) == before and engine.role_snapshot() is None
    assert not any(settings.journal_dir.iterdir())


def test_ram_stamp_opens_no_database_reads_no_clock_and_ignores_role_receipts(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    before = engine.rare_circuit_context_stamp
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("RAM stamp opened SQLite"))
    monkeypatch.setattr(engine, "clock", lambda: pytest.fail("RAM stamp read a clock"))
    engine._role_input_revision += 1
    engine._role_received_revision = -1
    assert engine.rare_circuit_context_stamp == before


def test_session_aba_choice_cannot_admit_an_old_request(owner):
    engine, _settings, _requests = _prepare(owner)
    before = engine.rare_circuit_context_stamp
    key = _read(engine)["fleet"]["selected"]["selection_key"]
    engine.select_estimate_ship(tuple(key))
    engine.select_estimate_ship(None)
    assert engine.rare_circuit_context_stamp != before
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        engine.rare_circuit_plan(1, request=("old",), context_stamp=before)


def test_real_committed_writer_after_snapshot_is_refused(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = rare_ship_plan.load

    def changed(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE market_observations SET sell_price=999 WHERE market_id=10")
            writer.execute("COMMIT")
        finally:
            writer.close()
        return result

    monkeypatch.setattr(rare_ship_plan, "load", changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="evidence changed"):
        _read(engine)


def test_reader_cannot_fall_back_from_a_refused_selection_to_the_current_ship(owner):
    engine, _settings, _requests = _prepare(owner)
    current = _read(engine)["fleet"]["selected"]["selection_key"]
    engine.select_estimate_ship((current[0], current[1], 999, current[3]))
    result = _read(engine)
    assert result["plan"]["status"] == "unavailable" and result["plan"]["proposals"] == []


def test_two_approaches_keep_separate_metadata_dates(conn):
    from tests.test_rare_ship_plan import run

    fixture(conn)
    conn.execute("UPDATE stations SET dist_from_star_ls=30 WHERE market_id=11")
    conn.execute("UPDATE stations SET dist_from_star_ls=800,last_seen_at='2026-09-14T19:00:00Z' WHERE market_id=10")
    circuit = run(conn)["proposals"][0]["circuit"]
    assert [leg["arrival"]["approach_ls"] for leg in circuit["legs"]] == [30, 800]
    assert circuit["buy_port"]["station_at"] == AT
    assert circuit["base"]["station_at"] == "2026-09-14T19:00:00Z"


@pytest.mark.parametrize("status_at", [None, "2026-09-14T21:00:00Z"])
def test_missing_or_future_status_date_is_not_a_current_open_certificate(conn, status_at):
    from tests.test_rare_ship_plan import run

    fixture(conn)
    conn.execute("UPDATE stations SET status_at=? WHERE market_id=10", (status_at,))
    circuit = run(conn)["proposals"][0]["circuit"]
    assert circuit["base"]["closed"] is None
    assert "port_status_unknown" in circuit["reasons"]
    assert circuit["base"]["coordinates_record_at"] == AT


@pytest.mark.parametrize(
    "kind,payload,expected",
    [
        ("started", {}, True),
        ("journal", {"cache_changes": ((999, ("markets:here",)),)}, True),
        ("journal", {"cache_changes": ((None, ("powerplay",)),)}, True),
        ("derived", {"cache_changes": ((None, ("powerplay", "guide")),)}, False),
        ("derived", {"cache_changes": ((999, ("markets:around",)),)}, True),
        ("journal", {"cache_changes": ((999, ("ground:survey", "guide")),)}, False),
        ("journal", {"cache_changes": None}, True),
        ("derived", {"cache_changes": ((True, ("markets:here",)),)}, True),
        ("journal", {"cache_changes": ((1, "markets:here"),)}, True),
        ("journal", {"cache_changes": ((1, ("unrecognized",)),)}, True),
        ("live", {}, False),
        ("journal_seen", {}, False),
        ("candidates", {}, False),
        ("ship_roles", {"received": True}, False),
        ("ground", {}, False),
        ("bgs_goal", {}, False),
        ("terms", {}, False),
        ("job", {"name": "markets", "running": True}, False),
        ("job", {"name": "markets", "running": False, "status": "error"}, True),
        ("job", {"name": "candidates", "running": False}, False),
        ("job", {"name": "derive", "running": False}, False),
    ],
)
def test_source_classification_covers_remote_origins_without_generic_repaint_invalidation(kind, payload, expected):
    assert engine_module.rare_source_event(kind, payload) is expected


def test_source_generation_changes_before_a_queued_listener_and_ignores_foreign_events(owner):
    engine, _settings, _requests = _prepare(owner)
    before = engine.rare_circuit_context_stamp
    received = []
    engine.subscribe(lambda _kind, _payload: received.append(engine.rare_circuit_context_stamp))
    engine._emit("journal", {"cache_changes": ((999999, ("markets:here",)),)})
    assert received[-1] != before and received[-1] == engine.rare_circuit_context_stamp
    after = engine.rare_circuit_context_stamp
    for kind in ("live", "journal_seen", "candidates", "ship_roles", "ground", "bgs_goal"):
        engine._emit(kind, {})
    engine._emit("derived", {"cache_changes": ((None, ("guide", "powerplay")),)})
    assert engine.rare_circuit_context_stamp == after
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        engine.rare_circuit_plan(1, request=("old",), context_stamp=before)


def test_market_choice_stamp_deduplicates_repairs_but_closes_aba(owner):
    engine, _settings, _requests = _prepare(owner)
    initial = market_selection.Snapshot({}, revision=0).stamp
    changed = market_selection.Snapshot({2: frozenset({11})}, revision=1).stamp
    returned = market_selection.Snapshot({}, revision=2).stamp
    engine._emit("market_selection", {"selection": {"stamp": initial}})
    before = engine.rare_circuit_context_stamp
    engine._emit("market_selection", {"changed": False, "selection": {"stamp": initial}})
    assert engine.rare_circuit_context_stamp == before
    engine._emit("market_selection", {"selection": {"stamp": changed}})
    engine._emit("market_selection", {"selection": {"stamp": returned}})
    assert engine.rare_circuit_context_stamp != before


def test_ui_guide_opt_out_skips_rare_reader_once_and_preserves_other_estimates(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    engine._job_role_context()
    calls = []
    original = rare_ship_plan.load

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(rare_ship_plan, "load", counted)
    opted = engine.guide(1, "Target", allow_enrichment=False, include_rare_plan=False)
    assert calls == []
    rare = next(item for item in opted["local_activity_evaluations"] if item["activity_key"] == "sell_rare_goods")
    assert rare["rare_plan_owner"] == "native_circuit"
    catalogue = rare["automatic"]["plan"]
    assert "planning_offers" in catalogue and "proposals" not in catalogue
    agents = next(item for item in opted["local_activity_evaluations"] if item["activity_key"] == "power_kills")
    assert "rare_plan_owner" not in agents and agents["automatic"]["plan"] is not None
    default = engine.guide(1, "Target", allow_enrichment=False)
    assert calls == [1]
    rare = next(item for item in default["local_activity_evaluations"] if item["activity_key"] == "sell_rare_goods")
    assert "rare_plan_owner" not in rare and rare["automatic"]["plan"] is not None


def test_commit_after_release_cannot_slip_between_coherent_read_and_reply(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = engine._read
    released = []

    class Reader:
        def __init__(self):
            self.connection = original()

        def execute(self, sql, *args):
            result = self.connection.execute(sql, *args)
            if sql == "RELEASE rare_circuit_inputs":
                writer = db.connect(settings.db_path)
                try:
                    writer.execute("BEGIN IMMEDIATE")
                    repo.set_meta(writer, fleet.DATASET_KEY, "different-synthetic-dataset")
                    writer.execute("COMMIT")
                    released.append(True)
                finally:
                    writer.close()
            return result

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(engine, "_read", Reader)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged, match="evidence changed"):
        _read(engine)
    assert released == [True]


def test_cargo_change_during_read_refuses_the_reply_without_relabeling_it(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = rare_ship_plan.load

    def changed(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        writer = db.connect(settings.db_path)
        try:
            rows = add(
                writer,
                [("Cargo", {"Vessel": "Ship", "Count": 15, "Inventory": [{"Name": "gold", "Count": 15}]})],
                start=120,
                line_start=5,
            )
        finally:
            writer.close()
        engine.live.feed_rows(rows)
        return result

    monkeypatch.setattr(rare_ship_plan, "load", changed)
    with pytest.raises(engine_module.candidate_engine.CandidateSelectionChanged):
        _read(engine)
