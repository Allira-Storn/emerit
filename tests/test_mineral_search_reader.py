"""Synthetic read-only spatial coverage and owner-derived extraction evidence."""

import json
from datetime import datetime, timedelta
from threading import Event

import pytest

from emerit import candidates, ground, sheet, trials
from emerit import mineral_search_reader as reader
from emerit.app import mineral_search_view as view
from emerit.i18n import interface
from emerit.mineral_search import Context, Request, SearchFailure
from emerit.records import EventRow
from emerit.rules import load_rules
from emerit.storage import db, repo

RULES = load_rules()
STAMP = "2026-10-11T12:00:00Z"
CONTEXT = Context(frozenset({"laser", "planetary"}))


def test_active_profile_uses_native_order_across_kinds_and_preserves_cross_file_ties(conn):
    assert repo.active_journal_scope(conn) is None
    with db.write_transaction(conn):
        for name, entries in (
            ("earlier", [("LoadGame", "before")]),
            ("same-file", [("NewCommander", "first"), ("LoadGame", "second"), ("Commander", "ignored")]),
            ("other-file", [("ClearSavedGame", "third")]),
        ):
            stamp = "2026-10-10T12:00:00Z" if name == "earlier" else STAMP
            rows = [
                EventRow(i, 0, stamp, event, 1, "Center", None, None, "{}", commander_scope=scope)
                for i, (event, scope) in enumerate(entries, 1)
            ]
            repo.insert_journal_rows(conn, name, rows)
            assert (
                repo.active_journal_scope(conn)
                == {"earlier": "before", "same-file": "second", "other-file": None}[name]
            )


def test_two_profile_events_cannot_hide_a_concurrent_login_in_another_file(conn):
    with db.write_transaction(conn):
        for name, events, scope in (("first", ["LoadGame"], "a"), ("second", ["NewCommander", "LoadGame"], "b")):
            repo.insert_journal_rows(
                conn,
                name,
                [
                    EventRow(i, 0, STAMP, event, 1, "Center", None, None, "{}", commander_scope=scope)
                    for i, event in enumerate(events, 1)
                ],
            )
    assert repo.active_journal_scope(conn) is None


def setup_system(conn, address, name, x=0, y=0, z=0):
    repo.upsert_system(conn, address, name, x, y, z, STAMP)
    repo.upsert_body_rings(
        conn,
        system_address=address,
        star_system=name,
        body_id=1,
        body_name=f"{name} 1",
        reserve_level="PristineResources",
        rings=[{"name": f"{name} 1 A Ring", "class": "eRingClass_Metalic"}],
        distance_ls=30,
        observed_at=STAMP,
        source="synthetic",
    )


def search(settings, commodity="platinum", radius=50, cancel=None):
    connection = db.connect_readonly(settings.db_path)
    try:
        return reader.read(
            connection, Request("Center", radius, commodity), CONTEXT, RULES, received_at=STAMP, cancel=cancel
        )
    finally:
        connection.close()


def test_exact_sphere_includes_center_and_boundary_without_markets_or_power(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    setup_system(conn, 2, "Boundary", -50)
    setup_system(conn, 3, "CubeCorner", 40, 40)
    setup_system(conn, 4, "Unknown", None, None, None)
    conn.execute("COMMIT")
    result = search(settings)
    assert result.system_count == 2
    assert {option.site.system for option in result.leads} == {"Center", "Boundary"}
    assert all(option.rate is None for option in result.leads)


def test_body_hotspots_do_not_prove_each_ring_and_empty_scan_is_distinct(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.upsert_ring_signals(
        conn,
        system_address=1,
        star_system="Center",
        body_id=1,
        body_name="Center 1",
        signals={"platinum": 3},
        observed_at=STAMP,
        source="synthetic",
    )
    repo.upsert_ring_signals(
        conn,
        system_address=1,
        star_system="Center",
        body_id=2,
        body_name="Center 1 A Ring",
        signals={},
        observed_at=STAMP,
        source="synthetic",
    )
    assert [
        tuple(row)
        for row in conn.execute(
            "SELECT system_address, star_system, body_id, body_name FROM ring_signals ORDER BY body_id"
        )
    ] == [(1, "Center", 1, "Center 1"), (1, "Center", 2, "Center 1 A Ring")]
    assert tuple(conn.execute("SELECT system_address, star_system, body_id, body_name FROM body_rings").fetchone()) == (
        1,
        "Center",
        1,
        "Center 1",
    )
    conn.execute("COMMIT")
    option = search(settings).leads[0]
    assert option.site.hotspot is False
    assert option.site.availability == "possible"
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM ring_signals WHERE body_id = 2")
    conn.execute("COMMIT")
    option = search(settings).leads[0]
    assert option.site.hotspot is None
    assert "body_hotspots_unassigned" in dict(option.site.facts)


def test_two_iridium_deposits_on_number_17_keep_active_sibling_and_capture_is_not_stock(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.upsert_body(
        conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
    )
    conn.execute(
        "INSERT INTO ground_spots (id, system_address, body_name, number, latitude, longitude, created_at, updated_at) VALUES (1, 1, 'Center 1', 17, 0, 0, ?, ?)",
        (STAMP, STAMP),
    )
    for identifier, longitude, commodity, state, source in (
        (1, 0, "iridium", "exhausted", "scanner"),
        (2, 1, "iridium", None, "scanner"),
        (3, 2, None, None, "screenshot"),
    ):
        conn.execute(
            "INSERT INTO ground_deposits (id, system_address, body_name, spot_id, latitude, longitude, radius, commodity, source, state, created_at, updated_at) VALUES (?, 1, 'Center 1', 1, 0, ?, 1000000, ?, ?, ?, ?, ?)",
            (identifier, longitude, commodity, source, state, STAMP, STAMP),
        )
    conn.execute("COMMIT")
    result = search(settings, "iridium")
    body = next(option.site for option in result.leads if option.site.kind == "ground")
    assert body.availability == "observed"
    deposits = [json.loads(value) for key, value in body.facts if key == "deposit"]
    assert len(deposits) == 2
    assert {deposit["state"] for deposit in deposits} == {"exhausted", "historical"}
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE ground_deposits SET state = 'exhausted' WHERE id = 2")
    conn.execute("COMMIT")
    body = next(option.site for option in search(settings, "iridium").leads if option.site.kind == "ground")
    assert body.availability == "possible"
    assert "all_noted_unavailable" in dict(body.facts)


def test_ground_search_keeps_the_resumed_number_and_the_order_of_a_capture_at_return(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    start, pause, resume, end = (f"2026-10-11T11:{minute}:00Z" for minute in ("00", "10", "20", "30"))
    conn.execute(
        "INSERT INTO ground_spots(id,system_address,body_name,number,latitude,longitude,created_at,updated_at) VALUES(1,1,'Center 1',17,0,0,?,?)",
        (start, start),
    )
    conn.execute("INSERT INTO ground_sorties VALUES(?,1,'Center 1',17,?,1)", (start, pause))
    conn.execute("INSERT INTO ground_sortie_resumptions VALUES(?,?,?)", (start, resume, end))
    repo.insert_ground_capture(conn, end, 1, "Center 1", 0, 0.13, 1_000_000, (start, resume))
    conn.execute("UPDATE ground_deposits SET commodity='iridium' WHERE source='screenshot'")
    conn.execute("COMMIT")
    body = next(option.site for option in search(settings, "iridium").leads if option.site.kind == "ground")
    assert [json.loads(value)["number"] for key, value in body.facts if key == "deposit"] == [17]


def test_unlocated_legacy_ore_is_presence_without_available_position(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    conn.execute(
        "INSERT INTO ground_spots (system_address, body_name, number, deposits, created_at, updated_at) VALUES (1, 'Center 1', 17, ?, ?, ?)",
        (ground.deposits_json([ground.Deposit("uranium")]), STAMP, STAMP),
    )
    conn.execute("COMMIT")
    body = next(option.site for option in search(settings, "uranium").leads if option.site.kind == "ground")
    assert body.availability == "possible"
    assert body.exploitation == "unlocated"


@pytest.mark.parametrize("fraction", ["", ".500"])
def test_owner_derived_session_counts_target_tons_not_basket(conn, settings, fraction):
    events = [
        {"timestamp": "2026-10-11T10:58:00Z", "event": "Location", "StarSystem": "Center", "SystemAddress": 1},
        {
            "timestamp": "2026-10-11T10:59:00Z",
            "event": "Loadout",
            "Ship": "type9",
            "CargoCapacity": 200,
            "Modules": [{"Item": "hpt_mininglaser_fixed_medium"}],
        },
        {
            "timestamp": "2026-10-11T10:59:30Z",
            "event": "SupercruiseExit",
            "StarSystem": "Center",
            "SystemAddress": 1,
            "Body": "Center 1 A Ring",
            "BodyID": 2,
            "BodyType": "PlanetaryRing",
        },
        {
            "timestamp": "2026-10-11T11:00:00Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
            "Remaining": 100.0,
        },
    ]
    # Ninety incidental tonnes must not become a platinum numerator.
    for index in range(100):
        seconds = (index + 1) * 36
        events.append(
            {
                "timestamp": f"2026-10-11T{11 + seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}Z",
                "event": "MiningRefined",
                "Type": "$platinum_name;" if index < 10 else "$osmium_name;",
            }
        )
    events.append(
        {"timestamp": "2026-10-11T12:01:00Z", "event": "SupercruiseEntry", "StarSystem": "Center", "SystemAddress": 1}
    )
    for event in events:
        event["timestamp"] = event["timestamp"].replace("Z", fraction + "Z")
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium")
    repo.insert_journal_rows(
        conn,
        "Synthetic.MineralSearch.01.log",
        [
            EventRow(index + 1, index, event["timestamp"], event["event"], 1, "Center", None, None, json.dumps(event))
            for index, event in enumerate(events)
        ],
    )
    conn.execute("COMMIT")
    trials.rebuild(conn, settings, RULES)
    assert conn.execute("SELECT tons FROM mining_sessions").fetchone()[0] == 100
    result = search(settings)
    assert result.comparable[0].rate == 10
    reference = result.comparable[0].references[0]
    assert reference.target_tons == 10
    assert reference.duration_s == 3600
    assert reference.started_at == "2026-10-11T11:00:00" + fraction + "Z"
    assert reference.ended_at == "2026-10-11T12:00:00" + fraction + "Z"
    assert reference.owner_started_at == "2026-10-11T10:59:30Z"
    assert reference.owner_ended_at == "2026-10-11T12:00:00Z"
    assert reference.first_event_id < reference.last_event_id
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM body_rings")
    conn.execute("COMMIT")
    unscanned = search(settings)
    assert not unscanned.comparable
    assert len(unscanned.leads) == 1
    assert unscanned.leads[0].site.name == "1 a"
    assert unscanned.leads[0].site.class_key is None
    assert unscanned.leads[0].site.exploitation == "unknown"
    assert unscanned.leads[0].references[0].target_tons == 10
    assert "classe et stock actuels inconnus" in sheet.render_text(view.detail(unscanned, 1, interface(), "fr"))
    # No direct insert/update of derived sessions appears in this fixture.


@pytest.mark.parametrize("body_id", [None, 0, 2])
def test_native_first_second_action_uses_arrival_anchor_and_foreign_actions_are_excluded(conn, settings, body_id):
    events = [
        {"timestamp": "2026-10-11T10:59:59.500Z", "event": "LaunchDrone", "Type": "FuelTransfer"},
        {
            "timestamp": "2026-10-11T11:00:00.300Z",
            "event": "SupercruiseExit",
            "StarSystem": "Center",
            "SystemAddress": 1,
            "Body": "Center 1 A Ring",
            "BodyID": body_id,
            "BodyType": "PlanetaryRing",
        },
        {"timestamp": "2026-10-11T11:00:00.500Z", "event": "LaunchDrone", "Type": "Prospector"},
        {
            "timestamp": "2026-10-11T11:00:00.600Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {
            "timestamp": "2026-10-11T11:20:00.600Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {
            "timestamp": "2026-10-11T11:40:00.600Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {"timestamp": "2026-10-11T12:00:00.500Z", "event": "MiningRefined", "Type": "$platinum_name;"},
        {"timestamp": "2026-10-11T12:01:00Z", "event": "SupercruiseEntry", "StarSystem": "Center", "SystemAddress": 1},
    ]
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium")
    events.insert(
        0, {"timestamp": "2026-10-11T10:58:00Z", "event": "Location", "StarSystem": "Center", "SystemAddress": 1}
    )
    events.insert(
        1,
        {
            "timestamp": "2026-10-11T10:59:00Z",
            "event": "Loadout",
            "Ship": "type9",
            "Modules": [{"Item": "hpt_mininglaser_fixed_medium"}],
        },
    )
    repo.insert_journal_rows(
        conn,
        "Synthetic.Subsecond.01.log",
        [
            EventRow(
                index + 1,
                index,
                event["timestamp"],
                event["event"],
                1,
                "Center",
                None,
                event.get("BodyID"),
                json.dumps(event),
            )
            for index, event in enumerate(events)
        ],
    )
    conn.execute("COMMIT")
    trials.rebuild(conn, settings, RULES)
    owner = conn.execute("SELECT body_id FROM mining_sessions").fetchall()
    assert len(owner) == 1 and owner[0][0] == body_id
    conn.execute("BEGIN IMMEDIATE")
    foreign = {"timestamp": "2026-10-11T11:00:00.400Z", "event": "ProspectedAsteroid"}
    repo.insert_journal_rows(
        conn,
        "Synthetic.Foreign.01.log",
        [EventRow(1, 0, foreign["timestamp"], foreign["event"], 2, "Other", None, None, json.dumps(foreign))],
    )
    conn.execute("COMMIT")
    result = search(settings)
    if body_id is None:
        assert not result.comparable
        reference = result.leads[0].references[0]
        assert reference.duration_s is None and not reference.complete
        assert result.leads[0].reasons == ("no_complete_reference",)
    else:
        reference = result.comparable[0].references[0]
        assert reference.started_at == "2026-10-11T11:00:00.500Z"
        assert reference.duration_s == 3600 and result.comparable[0].rate == 1
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE journal_events SET timestamp = 'malformed' WHERE event IN ('MiningRefined','ProspectedAsteroid','LaunchDrone') AND system_address = 1"
    )
    conn.execute("COMMIT")
    malformed = search(settings)
    assert not malformed.comparable
    assert malformed.leads[0].references[0].duration_s is None
    assert malformed.leads[0].reasons == ("no_complete_reference",)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "DELETE FROM journal_events WHERE event IN ('MiningRefined','ProspectedAsteroid','LaunchDrone') AND system_address = 1"
    )
    conn.execute("COMMIT")
    missing = search(settings)
    assert not missing.comparable
    assert missing.leads[0].references[0].duration_s is None


def test_adjacent_sessions_in_same_owner_second_are_not_double_attributed(conn, settings):
    events = [
        {"timestamp": "2026-10-11T10:58:00Z", "event": "Location", "StarSystem": "Center", "SystemAddress": 1},
        {
            "timestamp": "2026-10-11T10:59:00Z",
            "event": "Loadout",
            "Ship": "type9",
            "Modules": [{"Item": "hpt_mininglaser_fixed_medium"}],
        },
        {
            "timestamp": "2026-10-11T10:59:30Z",
            "event": "SupercruiseExit",
            "StarSystem": "Center",
            "SystemAddress": 1,
            "Body": "Center 1 A Ring",
            "BodyID": 2,
            "BodyType": "PlanetaryRing",
        },
        {
            "timestamp": "2026-10-11T11:00:00.200Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {
            "timestamp": "2026-10-11T11:20:00.200Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {
            "timestamp": "2026-10-11T11:40:00.200Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {"timestamp": "2026-10-11T12:00:00.200Z", "event": "MiningRefined", "Type": "$platinum_name;"},
        {
            "timestamp": "2026-10-11T12:00:00.300Z",
            "event": "SupercruiseEntry",
            "StarSystem": "Center",
            "SystemAddress": 1,
        },
        {
            "timestamp": "2026-10-11T12:00:00.400Z",
            "event": "SupercruiseExit",
            "StarSystem": "Center",
            "SystemAddress": 1,
            "Body": "Center 1 A Ring",
            "BodyID": 2,
            "BodyType": "PlanetaryRing",
        },
        {
            "timestamp": "2026-10-11T12:00:00.500Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {"timestamp": "2026-10-11T12:01:00.500Z", "event": "MiningRefined", "Type": "$platinum_name;"},
        {"timestamp": "2026-10-11T12:02:00Z", "event": "SupercruiseEntry", "StarSystem": "Center", "SystemAddress": 1},
    ]
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium")
    repo.insert_journal_rows(
        conn,
        "Synthetic.Adjacent.01.log",
        [
            EventRow(
                index + 1,
                index,
                event["timestamp"],
                event["event"],
                1,
                "Center",
                None,
                event.get("BodyID"),
                json.dumps(event),
            )
            for index, event in enumerate(events)
        ],
    )
    conn.execute("COMMIT")
    trials.rebuild(conn, settings, RULES)
    assert conn.execute("SELECT count(*) FROM mining_sessions").fetchone()[0] == 2
    result = search(settings)
    assert not result.comparable
    assert len(result.leads[0].references) == 2
    assert all(not reference.complete for reference in result.leads[0].references)


def test_cancelled_and_over_budget_search_do_not_return_partial_best(conn, settings, monkeypatch):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    setup_system(conn, 2, "Other", 1)
    conn.execute("COMMIT")
    cancel = Event()
    cancel.set()
    with pytest.raises(SearchFailure, match="cancelled"):
        search(settings, cancel=cancel)
    monkeypatch.setattr(reader, "MAX_SYSTEMS", 1)
    with pytest.raises(SearchFailure, match="budget_exceeded"):
        search(settings)


def test_queries_are_grouped_and_never_read_sales_or_ranking(conn, settings):
    conn.execute("BEGIN IMMEDIATE")
    for address in range(1, 20):
        setup_system(conn, address, "Center" if address == 1 else f"Local {address}", address - 1)
    conn.execute("COMMIT")
    statements = []
    connection = db.connect_readonly(settings.db_path)
    connection.set_trace_callback(statements.append)
    try:
        result = reader.read(connection, Request("Center", 50, "platinum"), CONTEXT, RULES, received_at=STAMP)
        assert connection.total_changes == 0
    finally:
        connection.close()
    assert len(result.leads) == 19
    assert sum("FROM ground_spots " in statement for statement in statements) == 1
    assert all(
        "FROM sales" not in statement and "FROM candidates" not in statement and "FROM markets" not in statement
        for statement in statements
    )


@pytest.mark.parametrize("stage", ["last_ground_projection", "comparison"])
def test_cancellation_at_final_computation_refuses_built_result(conn, settings, monkeypatch, stage):
    conn.execute("BEGIN IMMEDIATE")
    setup_system(conn, 1, "Center")
    repo.upsert_body(
        conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
    )
    conn.execute("COMMIT")
    cancel = Event()
    if stage == "last_ground_projection":
        original = ground.body_rows

        def cancelled_projection(*args, **kwargs):
            cancel.set()
            return original(*args, **kwargs)

        monkeypatch.setattr(ground, "body_rows", cancelled_projection)
    else:
        original = reader.compare

        def cancelled_comparison(*args, **kwargs):
            built = original(*args, **kwargs)
            cancel.set()
            return built

        monkeypatch.setattr(reader, "compare", cancelled_comparison)
    connection = db.connect_readonly(settings.db_path)
    try:
        with pytest.raises(SearchFailure, match="cancelled"):
            reader.read(connection, Request("Center", 50, "iridium"), CONTEXT, RULES, received_at=STAMP, cancel=cancel)
        assert connection.total_changes == 0
        recovered = reader.read(connection, Request("Center", 50, "iridium"), CONTEXT, RULES, received_at=STAMP)
        assert recovered.system_count == 1 and recovered.leads
        assert connection.total_changes == 0
    finally:
        connection.close()


def test_unscanned_historical_ring_preserves_full_native_display_name(conn, settings):
    native_name = "Center 1 AA Ring"
    events = [
        {"timestamp": "2026-10-11T10:58:00Z", "event": "Location", "StarSystem": "Center", "SystemAddress": 1},
        {
            "timestamp": "2026-10-11T10:59:00Z",
            "event": "Loadout",
            "Ship": "type9",
            "Modules": [{"Item": "hpt_mininglaser_fixed_medium"}],
        },
        {
            "timestamp": "2026-10-11T10:59:30Z",
            "event": "SupercruiseExit",
            "StarSystem": "Center",
            "SystemAddress": 1,
            "Body": native_name,
            "BodyID": 2,
            "BodyType": "PlanetaryRing",
        },
        {
            "timestamp": "2026-10-11T11:00:00Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
        },
        {
            "timestamp": "2026-10-11T11:20:00Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
            "Remaining": 100,
        },
        {
            "timestamp": "2026-10-11T11:40:00Z",
            "event": "ProspectedAsteroid",
            "Materials": [{"Name": "Platinum", "Proportion": 30.0}],
            "Remaining": 100,
        },
        {"timestamp": "2026-10-11T12:00:00Z", "event": "MiningRefined", "Type": "$platinum_name;"},
        {"timestamp": "2026-10-11T12:01:00Z", "event": "SupercruiseEntry", "StarSystem": "Center", "SystemAddress": 1},
    ]
    conn.execute("BEGIN IMMEDIATE")
    repo.upsert_system(conn, 1, "Center", 0, 0, 0, STAMP)
    repo.set_meta(conn, repo.TOOLS_META_KEY, "laser_medium")
    repo.insert_journal_rows(
        conn,
        "Synthetic.NativeName.01.log",
        [
            EventRow(
                index + 1,
                index,
                event["timestamp"],
                event["event"],
                1,
                "Center",
                None,
                event.get("BodyID"),
                json.dumps(event),
            )
            for index, event in enumerate(events)
        ],
    )
    conn.execute("COMMIT")
    trials.rebuild(conn, settings, RULES)
    assert conn.execute("SELECT body_name FROM mining_sessions").fetchone()[0] == native_name
    result = search(settings)
    assert not result.comparable and len(result.leads) == 1
    option = result.leads[0]
    assert option.site.name == option.references[0].site == "1 aa"
    assert dict(option.site.facts)["ring_name"] == native_name
    assert option.site.class_key is None and option.site.exploitation == "unknown"
    assert option.references[0].target_tons == 1 and option.references[0].duration_s == 3600
    assert native_name in view.table_rows(result.leads, interface())[0]["cells"][2][0]
    assert native_name in sheet.render_text(view.detail(result, 1, interface(), "fr"))


def test_mixed_harvest_confirms_both_ores_without_inventing_a_deposit_or_a_rig(conn, settings):
    with db.write_transaction(conn):
        setup_system(conn, 1, "Center")
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
        conn.execute(
            "INSERT INTO ground_samples(at,reason,system_address,body_name,latitude,longitude,radius,tonnes,mineral_tonnes)"
            " VALUES(?,'harvest',1,'Center 1',1,2,1000000,4,?)",
            (STAMP, '{"iridium":2,"platinum":1}'),
        )
    assert candidates.ground_seen_by_body(conn, 1) == {"center 1": {"iridium", "platinum"}}
    assert candidates._ground_rigs(conn, 1, RULES, [], [], None) == {"center 1": {"iridium": 0, "platinum": 0}}
    for ore in ("iridium", "platinum"):
        body = next(option.site for option in search(settings, ore).leads if option.site.kind == "ground")
        assert body.availability == "possible" and body.exploitation == "unlocated"
        assert "unlocated_ore" in dict(body.facts) and "deposit" not in dict(body.facts)


def _ground_option(settings, ore):
    result = search(settings, ore)
    return next(
        option
        for option in (*result.leads, *result.comparable, *result.rejected)
        if option.site.kind == "ground" and option.site.name == "Center 1"
    )


def test_conflicting_body_identifier_does_not_create_deposits_or_rigs(conn, settings):
    with db.write_transaction(conn):
        setup_system(conn, 1, "Center")
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
        for ordinal, ore in enumerate(("iridium", "monazite")):
            conn.execute(
                "INSERT INTO ground_samples(at,reason,system_address,body_name,body_id,latitude,longitude,radius,tonnes,ordinal,commodity)"
                " VALUES(?,'harvest',1,'Center 1',?,1,2,1000000,1,?,?)",
                (STAMP, ordinal + 1, ordinal, ore),
            )
    assert _ground_option(settings, "iridium").site.availability == "observed"
    assert "deposit" not in dict(_ground_option(settings, "monazite").site.facts)
    assert candidates.ground_seen_by_body(conn, 1) == {"center 1": {"iridium"}}
    (body,) = candidates._bodies(conn, 1, "Center", RULES)
    assert body["rigs_by_commodity"] == {"iridium": 1}


@pytest.mark.parametrize("unidentified", [False, True])
def test_ambiguous_harvests_remain_separate_until_identified(conn, unidentified):
    with db.write_transaction(conn):
        repo.upsert_system(conn, 1, "Center", 0, 0, 0, STAMP)
        for ordinal, ore in enumerate(("iridium", "monazite")):
            conn.execute(
                "INSERT INTO ground_samples(at,reason,system_address,body_name,body_id,latitude,longitude,radius,tonnes,ordinal,commodity)"
                " VALUES(?,'harvest',1,'Center 1',?,1,2,1000000,1,?,?)",
                (STAMP, ordinal + 1, ordinal, ore),
            )
        if unidentified:
            conn.execute(
                "INSERT INTO ground_samples(at,reason,system_address,body_name,latitude,longitude,radius,tonnes,ordinal,commodity)"
                " VALUES(?,'harvest',1,'Center 1',1,2,1000000,1,2,'platinum')",
                (STAMP,),
            )
    assert len(repo.ground_samples(conn, 1, all_scopes=True)) == 2 + unidentified
    assert not candidates.ground_seen_by_body(conn, 1)
    assert not candidates._ground_rigs(conn, 1, RULES, [], [], None)
    assert not candidates._bodies(conn, 1, "Center", RULES)
    with db.write_transaction(conn):
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
    assert candidates.ground_seen_by_body(conn, 1) == {"center 1": {"iridium"}}


def _surface_session(conn, profile, minute, ore, body_id=1, *, measured=False, refined=None, launch=None):
    events = [
        ("LoadGame", {"Ship": "LakonMiner"}),
        (
            "Location",
            {"StarSystem": "Center", "SystemAddress": 1, "Body": "Center 1", "BodyType": "Planet", "BodyID": body_id},
        ),
        ("LaunchSRV", {"SRVType": "mev_rhino"}),
        ("MiningRefined", {"Type": ore}),
        ("MiningRefined", {"Type": ore}),
        ("DockSRV", {}),
    ]
    if measured:
        events = events[:3] + [("MiningRefined", {"Type": ore})] * 36 + events[-1:]
        seconds = [0, 1, 2] + [30 + burst * 177 + offset for burst in range(3) for offset in range(12)] + [420]
    else:
        seconds = list(range(len(events)))
    if launch:
        events[2][1].update(launch)
    if refined:
        events = [(kind, dict(data, **refined) if kind == "MiningRefined" else data) for kind, data in events]
    rows = []
    for index, (second, (kind, data)) in enumerate(zip(seconds, events, strict=True)):
        stamp = (datetime(2026, 10, 11, 11, minute) + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append(
            EventRow(
                index + 1,
                index,
                stamp,
                kind,
                1,
                "Center",
                None,
                data.get("BodyID"),
                json.dumps(dict(data, timestamp=stamp, event=kind)),
                commander_scope=profile,
            )
        )
    repo.insert_journal_rows(conn, f"Synthetic.Surface.{minute}.log", rows)


@pytest.mark.parametrize("origin", ["previous_profile", "other_body"])
def test_rebuilt_surface_sessions_only_supply_the_matching_profile_and_body(conn, settings, origin):
    with db.write_transaction(conn):
        setup_system(conn, 1, "Center")
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
        if origin == "previous_profile":
            _surface_session(conn, "first", 1, "iridium")
        else:
            _surface_session(conn, "second", 1, "iridium", body_id=2)
        _surface_session(conn, "second", 2, "monazite")
    trials.rebuild(conn, settings, RULES)
    assert [row[0] for row in conn.execute("SELECT tons FROM mining_sessions ORDER BY session_id")] == [2, 2]
    assert repo.active_journal_scope(conn) == "second"
    assert [ref.target_tons for ref in _ground_option(settings, "monazite").references] == [2]
    assert not _ground_option(settings, "iridium").references
    (body,) = candidates._bodies(conn, 1, "Center", RULES)
    assert body["refined"] == {"monazite": 2}
    assert candidates.ground_seen_by_body(conn, 1) == {"center 1": {"monazite"}}


@pytest.mark.parametrize("origin", ["previous_profile", "other_body"])
def test_sortie_rates_and_measured_rigs_are_personal_even_for_the_same_ore(conn, settings, origin):
    with db.write_transaction(conn):
        setup_system(conn, 1, "Center")
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
        if origin == "previous_profile":
            _surface_session(conn, "first", 1, "iridium", measured=True)
        else:
            _surface_session(conn, "second", 1, "iridium", body_id=2, measured=True)
        _surface_session(conn, "second", 11, "iridium", measured=True)
    trials.rebuild(conn, settings, RULES)
    assert [row[0] for row in conn.execute("SELECT rigs FROM mining_sessions ORDER BY session_id")] == [2, 2]
    summary = candidates._family_summary(conn, 1, True, RULES, {}, "Center 1")
    assert summary.tons == summary.rig_tons == 36
    assert summary.vehicle_sessions == 1
    assert [ref.target_tons for ref in _ground_option(settings, "iridium").references] == [36]


@pytest.mark.parametrize("detail", [{"BodyID": 2}, {"Body": "Center 2"}, {"BodyName": "Center 2"}])
def test_conflicting_native_refinement_cannot_supply_a_body_measurement(conn, settings, detail):
    with db.write_transaction(conn):
        setup_system(conn, 1, "Center")
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
        _surface_session(conn, "second", 1, "iridium", body_id=None, measured=True, refined=detail)
    trials.rebuild(conn, settings, RULES)
    assert conn.execute("SELECT tons FROM mining_sessions").fetchone()[0] == 36
    assert not candidates.ground_seen_by_body(conn, 1)
    assert not _ground_option(settings, "iridium").references
    summary = candidates._family_summary(conn, 1, True, RULES, {}, "Center 1")
    assert summary.tons == summary.rig_tons == summary.vehicle_sessions == 0


def test_launch_and_refining_must_agree_even_before_a_scan(conn, settings):
    with db.write_transaction(conn):
        repo.upsert_system(conn, 1, "Center", 0, 0, 0, STAMP)
        _surface_session(
            conn,
            "second",
            1,
            "iridium",
            body_id=None,
            measured=True,
            launch={"BodyID": 1, "Body": "Center 1"},
            refined={"BodyID": 2},
        )
    trials.rebuild(conn, settings, RULES)
    assert conn.execute("SELECT tons FROM mining_sessions").fetchone()[0] == 36
    assert not candidates.ground_seen_by_body(conn, 1)
    assert not candidates._bodies(conn, 1, "Center", RULES)
    assert not candidates._family_summary(conn, 1, True, RULES, {}, "Center 1").rig_tons


def test_only_admitted_surface_evidence_introduces_unscanned_systems(conn, settings):
    with db.write_transaction(conn):
        for address, name in [(1, "Center"), (2, "Other"), (3, "Mixed")]:
            repo.upsert_system(conn, address, name, 0, 0, 0, STAMP)
        _surface_session(conn, "first", 1, "iridium")
        repo.insert_journal_rows(
            conn,
            "NewProfile",
            [EventRow(1, 0, STAMP, "LoadGame", 2, "Other", None, None, "{}", commander_scope="second")],
        )
        for address, profile in [(2, "first"), (3, "second")]:
            conn.execute(
                "INSERT INTO ground_samples(at,reason,system_address,body_name,latitude,longitude,radius,tonnes,ordinal,commander_scope,mineral_tonnes)"
                " VALUES(?,'harvest',?,'Example 1',1,2,1000000,2,?,?,?)",
                (STAMP, address, address, profile, '{"iridium":1,"monazite":1}'),
            )
    trials.rebuild(conn, settings, RULES)
    assert candidates._universe(conn, frozenset({"planetary"})) == {3: "Mixed"}


def test_inconsistent_owner_within_one_session_never_supplies_personal_tonnage(conn, settings):
    with db.write_transaction(conn):
        setup_system(conn, 1, "Center")
        repo.upsert_body(
            conn, 1, "Center", 1, "Center 1", "High metal content body", "Planet", True, 30, 0.1, STAMP, "synthetic"
        )
        _surface_session(conn, "second", 1, "iridium")
        conn.execute("UPDATE journal_events SET commander_scope='first' WHERE event='MiningRefined' AND line_no=4")
    trials.rebuild(conn, settings, RULES)
    assert conn.execute("SELECT tons FROM mining_sessions").fetchone()[0] == 2
    assert not _ground_option(settings, "iridium").references
    assert not candidates.ground_seen_by_body(conn, 1)
