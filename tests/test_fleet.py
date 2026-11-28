# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native fleet ownership is private, bounded and independent of advice selection."""

from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from emerit import fleet, fleet_history
from emerit.journal.events import JournalContext, build_row
from emerit.rules import load_rules
from emerit.storage import db, repo, schema

COLLECTION = "7c495baf-14d4-4b0f-a22c-e4c303cc55fa"
NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)


def add(conn, events, *, fid="F_SYNTHETIC_1", file="Journal.synthetic.01.log", start=0, line_start=0):
    scope = fleet.scope_for(COLLECTION, fid)
    rows = []
    for index, (kind, values) in enumerate(events, 1):
        payload = {"event": kind, "timestamp": (NOW + timedelta(seconds=start + index)).isoformat(), **values}
        row = build_row(payload, index + line_start, (index + line_start) * 100, JournalContext())
        row.commander_scope = scope
        row.fleet_ship_id = values.get("ShipID") if kind == "Loadout" and type(values.get("ShipID")) is int else None
        rows.append(row)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, fleet.DATASET_KEY, COLLECTION)
    repo.insert_journal_rows(conn, file, rows)
    conn.execute("COMMIT")
    return rows


def outfit(identity=1, *, capacity=72, name=None, damage=24):
    return {
        "Ship": "anaconda",
        "ShipID": identity,
        "ShipName": name,
        "CargoCapacity": capacity,
        "MaxJumpRange": 38.5,
        "Modules": [
            {
                "Slot": "LargeHardpoint1",
                "Item": "hpt_beamlaser_fixed_large",
                "Engineering": {"Modifiers": [{"Label": "DamagePerSecond", "Value": damage}]},
            },
            {"Slot": "Slot01", "Item": "int_hyperdrive_size5_class5"},
        ],
    }


def base(identity=1):
    return [
        ("LoadGame", {"ShipID": identity}),
        ("GameModeChange", {"GameMode": "MainGame"}),
        ("Loadout", outfit(identity)),
    ]


def read(conn, selection=None):
    return fleet.load(conn, load_rules(), NOW, selection)


def test_a_sheet_rechecks_the_fleet_against_its_own_journal_snapshot(conn, settings, monkeypatch):
    add(conn, base())
    history = fleet_history.FleetHistory()
    original = repo.fleet(conn)
    direct = repo._read_fleet
    reads = []

    def counted(reader):
        reads.append(reader)
        return direct(reader)

    monkeypatch.setattr(repo, "_read_fleet", counted)
    with (
        closing(db.connect_readonly(settings.db_path)) as reader,
        history.using(reader),
        repo.fleet_read_snapshot(reader),
    ):
        assert repo.fleet(reader) == original
        assert read(reader)["selected"]["capacity"] == 72
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE journal_events SET payload=json_set(payload, '$.CargoCapacity', 39) WHERE event='Loadout'")
        conn.commit()
        assert repo.fleet(reader) == original
        with history.using(conn):
            assert repo.fleet(conn).current.capacity == 39
            assert read(conn)["selected"]["capacity"] == 39
        assert repo.fleet(reader).current.capacity == 72
        assert read(reader)["selected"]["capacity"] == 72
    with history.using(conn):
        assert repo.fleet(conn).current.capacity == 39
        count = len(reads)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "ui:test", "unrelated")
        conn.commit()
        assert repo.fleet(conn).current.capacity == 39 and len(reads) == count
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM journal_events WHERE event='Loadout'")
        assert repo.fleet(conn).current is None
        conn.rollback()
        assert repo.fleet(conn).current.capacity == 39
    assert reads[:2] == [reader, conn]


def test_journal_identity_is_local_to_the_file_and_requires_the_native_source(conn, tmp_path, monkeypatch):
    add(conn, base())
    history = fleet_history.FleetHistory()
    direct = repo._read_fleet
    reads = []

    def counted(reader):
        reads.append(reader)
        return direct(reader)

    monkeypatch.setattr(repo, "_read_fleet", counted)
    with history.using(conn):
        expected = repo.fleet(conn)
        with closing(db.connect(tmp_path / "cloned.sqlite3")) as clone:
            conn.backup(clone)
            with history.using(clone):
                assert repo.fleet(clone) == expected and reads == [conn, clone]
                assert repo.fleet(clone) == expected and len(reads) == 2
        conn.execute("CREATE TEMP VIEW journal_events AS SELECT * FROM main.journal_events WHERE 0")
        assert repo.fleet(conn).current is None
        conn.execute("DROP VIEW temp.journal_events")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TRIGGER journal_event_revision_update")
        assert repo.fleet(conn) == expected
        conn.execute("CREATE TRIGGER journal_event_revision_update AFTER UPDATE ON journal_events BEGIN SELECT 1; END")
        assert repo.fleet(conn) == expected
        conn.execute("UPDATE journal_events SET payload=json_set(payload,'$.CargoCapacity',17) WHERE event='Loadout'")
        assert repo.fleet(conn).current.capacity == 17
        conn.rollback()
        assert repo.fleet(conn) == expected


def test_reused_native_payloads_stay_detached_and_count_against_each_reads_budget(monkeypatch):
    history = fleet_history.FleetHistory(max_bytes=120, max_entries=1)
    direct = fleet._decode_payload
    reads = []

    def counted(text):
        reads.append(text)
        return direct(text)

    monkeypatch.setattr(fleet, "_decode_payload", counted)
    raw = '{"cargo":["é"]}'
    budget = [0]
    fleet._payload(raw, budget, history)["cargo"].clear()
    assert fleet._payload(raw, budget, history) == {"cargo": ["é"]}
    assert budget == [2 * len(raw.encode())] and reads == [raw]
    monkeypatch.setattr(fleet, "MAX_READ_BYTES", budget[0])
    with pytest.raises(ValueError, match="read_budget_exceeded"):
        fleet._payload(raw, budget, history)
    with pytest.raises(ValueError, match="invalid_payload"):
        fleet._payload('{"a":2,"a":3}', [0], history)
    fleet._payload('{"cargo":[]}', [0], history)
    assert fleet._payload(raw, [0], history) == {"cargo": ["é"]} and reads.count(raw) == 2


def test_advancing_the_clock_rechecks_vehicle_launches_with_reused_native_payloads(conn):
    add(conn, base() + [("LaunchSRV", {"SRVType": "mev_rhino"})])
    rules = load_rules()
    start, end = (NOW + timedelta(seconds=seconds) for seconds in (3, 5))
    expected = [fleet.load(conn, rules, moment) for moment in (start, end)]
    with fleet_history.FleetHistory().using(conn):
        assert [fleet.load(conn, rules, moment) for moment in (start, end)] == expected
    assert not expected[0]["selected"]["mining_equipment"].get("vehicle")
    assert expected[1]["selected"]["mining_equipment"]["vehicle"] == "mev_rhino"


def test_a_cached_loadout_still_leaves_the_reference_window_as_the_clock_advances(conn):
    add(conn, base() + [("Loadout", outfit(capacity=150))])
    rules = load_rules()
    early = NOW + timedelta(seconds=5)
    late = NOW + timedelta(days=fleet.REFERENCE_DAYS, seconds=4)
    expected = [fleet.load(conn, rules, moment) for moment in (early, late)]
    with fleet_history.FleetHistory().using(conn):
        assert [fleet.load(conn, rules, moment) for moment in (early, late)] == expected
    assert expected[0]["selected"]["admissible_loadout_ids"] == (3, 4)
    assert expected[1]["selected"]["admissible_loadout_ids"] == (4,)


def test_two_same_model_ships_and_selected_equipment_are_distinct(conn):
    rows = add(
        conn,
        base()
        + [
            ("Loadout", outfit(2, capacity=160, damage=55)),
            ("StoredShips", {"ShipsHere": [{"ShipID": 1, "ShipType": "anaconda"}], "ShipsRemote": []}),
        ],
    )
    data = read(conn)
    assert len(data["ships"]) == 2 and data["selected"]["ship"]["ship_id"] == 2
    assert data["selected"]["capacity"] == 160 and data["selected"]["weapon_profile"]["total_nominal_dps"] == 55
    other = next(ship["key"] for ship in data["ships"] if ship["ship_id"] == 1)
    selected = read(conn, other)["selected"]
    assert selected["capacity"] == 72 and not selected["is_current"]
    assert selected["admissible_loadout_ids"] == (3,)
    assert selected["at"] == rows[2].timestamp and selected["at"] != data["inventory_at"]
    assert fleet.resolve(data, other)["reasons"] == ["selection_not_loaded"]


def test_owner_switch_cannot_adopt_another_commanders_identical_number(conn):
    add(conn, base(), fid="F_SYNTHETIC_1")
    add(conn, base(), fid="F_SYNTHETIC_2", file="Journal.synthetic.02.log", start=10)
    data = read(conn)
    assert len(data["ships"]) == 1 and data["commander_scope"] == fleet.scope_for(COLLECTION, "F_SYNTHETIC_2")
    foreign = (COLLECTION, fleet.scope_for(COLLECTION, "F_SYNTHETIC_1"), 1, "observed_history")
    assert read(conn, foreign)["selected"]["status"] == "unavailable"


def test_srv_login_cannot_select_an_existing_ship_with_the_same_number(conn):
    add(conn, base(7))
    ship = read(conn)["current_key"]
    add(
        conn,
        [("LoadGame", {"Ship": "MEV_Rhino", "ShipID": 7}), ("GameModeChange", {"GameMode": "MainGame"})],
        file="Journal.synthetic.02.log",
        start=10,
    )
    assert read(conn)["current_key"] is None
    selected = read(conn, ship)["selected"]
    assert not selected["is_current"] and selected["capacity"] == 72
    add(conn, [("Loadout", outfit(7))], file="Journal.synthetic.02.log", start=14, line_start=3)
    assert read(conn)["current_key"] == ship


def test_unknown_latest_startup_does_not_fall_back_to_known_owner(conn):
    add(conn, base())
    add(conn, [("LoadGame", {"ShipID": 1})], fid=None, file="Journal.synthetic.02.log", start=10)
    assert read(conn)["reasons"] == ["identity_unknown"]


@pytest.mark.parametrize("boundary", ["NewCommander", "ClearSavedGame", "ShipyardNew"])
def test_reset_or_reacquisition_rejects_the_old_choice(conn, boundary):
    add(conn, base())
    previous = read(conn)["current_key"]
    values = {"NewShipID": 1, "ShipType": "anaconda"} if boundary == "ShipyardNew" else {}
    add(
        conn,
        [(boundary, values), ("GameModeChange", {"GameMode": "MainGame"}), ("Loadout", outfit())],
        file="Journal.synthetic.02.log",
        start=10,
    )
    data = read(conn)
    assert data["current_key"] != previous
    assert read(conn, previous)["selected"]["status"] == "unavailable"
    assert data["selected"]["admissible_loadout_ids"] == (6,)


def test_operation_does_not_replace_galactic_equipment(conn):
    add(conn, base() + [("GameModeChange", {"GameMode": "Operation"}), ("Loadout", outfit(capacity=1000))])
    data = read(conn)
    assert data["current_key"] is None and data["mode"] == "Operation"
    key = data["ships"][0]["key"]
    selected = read(conn, key)["selected"]
    assert selected["capacity"] == 72 and selected["admissible_loadout_ids"] == (3,)


def test_startup_loadout_waits_for_native_main_game_confirmation(conn):
    add(conn, [("LoadGame", {"ShipID": 1}), ("Loadout", outfit()), ("GameModeChange", {"GameMode": "MainGame"})])
    assert read(conn)["selected"]["capacity"] == 72


def test_without_mode_no_owned_equipment_is_invented(conn):
    add(conn, [("LoadGame", {"ShipID": 1}), ("Loadout", outfit())])
    data = read(conn)
    assert data["current_key"] is None
    assert read(conn, data["ships"][0]["key"])["selected"]["reasons"] == ["equipment_unknown"]


def test_stored_list_omission_is_not_sale_and_current_is_kept(conn):
    add(conn, base() + [("Loadout", outfit(2)), ("StoredShips", {"ShipsHere": [], "ShipsRemote": []})])
    data = read(conn)
    assert {ship["ship_id"]: ship["ownership"] for ship in data["ships"]} == {1: "unconfirmed", 2: "observed"}


def test_partial_inventory_never_claims_complete(conn):
    add(conn, base() + [("StoredShips", {"ShipsHere": [None, {"ShipID": 3}]})])
    data = read(conn)
    assert not data["complete"] and "inventory_partial" in data["reasons"]


def test_sale_name_and_transfer_are_native_not_time_inferred(conn):
    add(
        conn,
        base()
        + [
            ("SetUserShipName", {"ShipID": 1, "UserShipName": "Synthetic transport", "UserShipId": "SYN-1"}),
            ("ShipyardTransfer", {"ShipID": 1, "MarketID": 777, "ShipMarketID": 555, "TransferTime": 1}),
        ],
    )
    data = read(conn)
    assert data["ships"][0]["name"] == "Synthetic transport"
    assert data["ships"][0]["location"]["ShipMarketID"] == 555
    old = data["current_key"]
    add(conn, [("SellShipOnRebuy", {"SellShipId": 1})], file="Journal.synthetic.02.log", start=10)
    assert read(conn, old)["selected"]["status"] == "unavailable"


@pytest.mark.parametrize("identity, expected", [(0, True), (True, False), (-1, False)])
def test_exact_nonnegative_native_id(conn, identity, expected):
    add(conn, base(identity))
    data = read(conn)
    assert (data["selected"]["status"] == "received") is expected


def test_invalid_dataset_is_preserved_and_not_repaired(conn):
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, fleet.DATASET_KEY, "invalid synthetic identity")
    fleet.initialize_dataset(conn)
    conn.execute("COMMIT")
    assert repo.get_meta(conn, fleet.DATASET_KEY) == "invalid synthetic identity"
    assert read(conn)["reasons"] == ["dataset_identity_unknown"]


def test_budget_refuses_complete_projection(conn, monkeypatch):
    add(conn, base())
    monkeypatch.setattr(fleet, "MAX_READ_BYTES", 1)
    assert read(conn)["reasons"] == ["read_budget_exceeded"]


def test_short_context_events_and_large_inventories_keep_the_same_ship_evidence(conn, monkeypatch):
    names = [("SetUserShipName", {"ShipID": 1, "UserShipName": f"Étoile {number}"}) for number in range(24)]
    inventory = {"ShipID": 2, "ShipType": "anaconda", "Name": "Astéroïde", "extra": "é" * 2200}
    add(conn, base() + names + [("StoredShips", {"ShipsHere": [inventory], "ShipsRemote": []})])
    with monkeypatch.context() as patch:
        patch.setattr(fleet, "INLINE_CONTEXT_BYTES", 0)
        expected = read(conn)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        assert read(conn) == expected
    finally:
        conn.set_trace_callback(None)
    assert expected["selected"]["capacity"] == 72 and expected["ship_count"] == 2
    assert sum(query.startswith("SELECT payload FROM journal_events") for query in statements) < len(names)
    budget = conn.execute("SELECT sum(length(CAST(payload AS BLOB))) FROM journal_events").fetchone()[0]
    monkeypatch.setattr(fleet, "MAX_READ_BYTES", budget - 1)
    assert read(conn)["reasons"] == ["read_budget_exceeded"]


def test_an_unread_old_context_event_never_decodes_its_text(conn, monkeypatch):
    add(conn, [("Died", {})] + base())
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET payload=CAST(x'80' AS TEXT) WHERE event='Died'")
    conn.commit()
    monkeypatch.setattr(fleet, "MAX_CHANGES", 2)
    snapshot = read(conn)
    assert snapshot["selected"]["capacity"] == 72
    assert snapshot["reasons"] == ["historical_loadouts_partial"]


def test_native_reader_keeps_names_in_a_utf16_database(tmp_path):
    with closing(db.connect(tmp_path / "fleet.sqlite3")) as conn:
        conn.execute("PRAGMA encoding='UTF-16le'")
        schema.initialize(conn)
        assert conn.execute("PRAGMA encoding").fetchone()[0] == "UTF-16le"
        stored = {"ShipID": 2, "ShipType": "anaconda", "Name": "Étoile"}
        add(conn, base() + [("StoredShips", {"ShipsHere": [stored], "ShipsRemote": []})])
        assert next(ship["name"] for ship in read(conn)["ships"] if ship["ship_id"] == 2) == "Étoile"


def test_thousands_of_old_snapshots_do_not_hide_the_latest_configuration(conn):
    add(conn, base() + [("Loadout", outfit(capacity=index + 1)) for index in range(2500)], start=-2504)
    statements = []
    conn.set_trace_callback(statements.append)
    data = read(conn)
    conn.set_trace_callback(None)
    assert data["selected"]["status"] == "received" and data["selected"]["capacity"] == 2500
    assert len(data["selected"]["admissible_loadout_ids"]) == fleet.MAX_REFERENCE_LOADOUTS
    assert 3 not in data["selected"]["admissible_loadout_ids"]
    assert data["reasons"] == ["historical_loadouts_partial"] and not data["complete"]
    decoded = [statement for statement in statements if statement.startswith("SELECT payload FROM journal_events")]
    assert len(decoded) < 300


def test_old_latest_loadout_keeps_its_native_mode_proof_without_entire_history(conn):
    add(conn, base(), start=-40 * 24 * 3600)
    data = read(conn)
    assert data["selected"]["status"] == "received" and data["selected"]["capacity"] == 72
    assert data["selected"]["at"] < (NOW - timedelta(days=31)).isoformat()


@pytest.mark.parametrize("text", ['{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}', "[" + "[]" + "]"])
def test_invalid_json_does_not_become_native_fact(text):
    with pytest.raises(ValueError):
        fleet._payload(text, [0])


def test_ambiguous_cross_file_order_is_refused(conn):
    add(conn, base(), file="Journal.synthetic.01.log")
    add(conn, base(), file="Journal.synthetic.02.log")
    assert read(conn)["reasons"] == ["native_order_ambiguous"]


def test_null_repair_is_idempotent_and_never_overwrites_known_conflict(conn):
    rows = add(conn, base())
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET commander_scope=NULL,fleet_ship_id=NULL")
    assert repo.insert_journal_rows(conn, "Journal.synthetic.01.log", rows) == 0
    before = list(conn.execute("SELECT event_id,payload,commander_scope,fleet_ship_id FROM journal_events"))
    assert repo.insert_journal_rows(conn, "Journal.synthetic.01.log", rows) == 0
    assert [tuple(row) for row in before] == [
        tuple(row) for row in conn.execute("SELECT event_id,payload,commander_scope,fleet_ship_id FROM journal_events")
    ]
    conn.execute("UPDATE journal_events SET commander_scope='foreign' WHERE event_id=3")
    repo.insert_journal_rows(conn, "Journal.synthetic.01.log", rows)
    assert conn.execute("SELECT commander_scope FROM journal_events WHERE event_id=3").fetchone()[0] == "foreign"
    conn.execute("COMMIT")


def test_private_fleet_migration_is_idempotent_even_after_a_partial_schema(conn):
    conn.execute("PRAGMA user_version=49")
    schema.initialize(conn)
    schema.initialize(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.SCHEMA_VERSION
    assert {row[1] for row in conn.execute("PRAGMA table_info(journal_events)")} >= {"commander_scope", "fleet_ship_id"}
    assert {row[1] for row in conn.execute("PRAGMA index_list(journal_events)")} >= {
        "journal_fleet_context",
        "journal_fleet_loadout",
    }


def test_galactic_equipment_older_than_window_survives_recent_operation(conn):
    add(conn, base(), start=-40 * 24 * 3600)
    add(
        conn,
        [("GameModeChange", {"GameMode": "Operation"}), ("Loadout", {**outfit(capacity=1000), "Ship": "python"})],
        file="Journal.synthetic.01.log",
        start=-10,
        line_start=3,
    )
    data = read(conn)
    selected = read(conn, data["ships"][0]["key"])["selected"]
    assert selected["status"] == "received" and selected["capacity"] == 72
    assert selected["ship"]["model"] == selected["payload"]["Ship"] == "anaconda"


def test_recent_operation_metadata_cannot_relabel_the_galactic_payload(conn):
    add(
        conn,
        base()
        + [
            ("GameModeChange", {"GameMode": "Operation"}),
            ("Loadout", {**outfit(capacity=1000), "Ship": "python", "ShipName": "Borrowed synthetic"}),
        ],
    )
    data = read(conn)
    selected = read(conn, data["ships"][0]["key"])["selected"]
    assert selected["ship"]["model"] == selected["payload"]["Ship"] == "anaconda"
    assert selected["ship"]["name"] != "Borrowed synthetic"


def test_unknown_global_save_boundary_revokes_an_earlier_known_current(conn):
    add(conn, base())
    previous = read(conn)["current_key"]
    add(conn, [("ClearSavedGame", {})], fid=None, file="Journal.synthetic.02.log", start=10)
    data = read(conn, previous)
    assert data["status"] == "unknown" and data["current_key"] is None
    assert data["selected"] is None and data["reasons"] == ["identity_unknown"]


def test_malformed_start_is_bounded_before_decode_and_no_sql_json_is_used(conn):
    add(conn, base())
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET payload='{' WHERE event='LoadGame'")
    conn.execute("COMMIT")
    statements = []
    conn.set_trace_callback(statements.append)
    data = read(conn)
    conn.set_trace_callback(None)
    assert data["status"] == "unknown" and data["reasons"] == ["invalid_native_evidence"]
    assert not any("json_" in statement.casefold() for statement in statements)


def test_latest_startup_in_the_same_second_uses_native_line_not_replay_id(conn):
    stamp = (NOW - timedelta(seconds=1)).isoformat()
    add(conn, [("LoadGame", {"ShipID": 1, "timestamp": stamp})], fid=None, line_start=3)
    add(conn, [(kind, {**values, "timestamp": stamp}) for kind, values in base()])
    assert read(conn)["reasons"] == ["identity_unknown"]


def test_exact_pinned_outfit_survives_a_new_configuration_without_latest_fallback(conn):
    add(conn, base())
    original = read(conn)["selected"]
    add(conn, [("Loadout", outfit(capacity=160, damage=60))], start=10, line_start=3)
    assert read(conn)["selected"]["capacity"] == 160
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    assert pinned["status"] == "received" and pinned["capacity"] == 72
    assert pinned["loadout_ref"] == original["loadout_ref"]
    assert pinned["weapon_profile"]["total_nominal_dps"] == 24


def test_pinned_reference_uses_source_hash_not_reused_replay_event_id(conn):
    add(conn, base())
    original = read(conn)["selected"]
    reference = original["loadout_ref"] | {"event_id": 900000}
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], reference)
    assert pinned["status"] == "received" and pinned["loadout_ref"]["event_id"] == 3
    assert pinned["capacity"] == 72


@pytest.mark.parametrize(
    "field,value",
    [
        ("file_name", "Journal.other.log"),
        ("line_no", 4),
        ("timestamp", "2026-09-13T20:00:00Z"),
        ("sha256", "0" * 64),
    ],
)
def test_missing_or_changed_pin_is_unavailable_even_with_latest_same_ship(conn, field, value):
    add(conn, base())
    original = read(conn)["selected"]
    pinned = fleet.load_reference(
        conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"] | {field: value}
    )
    assert pinned["status"] == "unknown" and pinned["payload"] is None
    assert pinned["reasons"] == ["reference_unavailable"]


@pytest.mark.parametrize("boundary", ["NewCommander", "ClearSavedGame", "ShipyardNew"])
def test_pin_from_previous_save_or_acquisition_does_not_attach_to_reused_ship_id(conn, boundary):
    add(conn, base())
    original = read(conn)["selected"]
    values = {"NewShipID": 1, "ShipType": "anaconda"} if boundary == "ShipyardNew" else {}
    add(
        conn,
        [(boundary, values), ("GameModeChange", {"GameMode": "MainGame"}), ("Loadout", outfit())],
        file="Journal.synthetic.02.log",
        start=10,
    )
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    assert pinned["status"] != "received" and pinned["payload"] is None


def test_an_operation_pin_is_not_adopted_as_a_galactic_configuration(conn):
    add(conn, base() + [("GameModeChange", {"GameMode": "Operation"}), ("Loadout", outfit(capacity=1000))])
    galactic = read(conn)
    import hashlib

    row = dict(
        conn.execute(
            "SELECT e.event_id,f.file_name,e.line_no,e.timestamp,e.payload FROM journal_events e JOIN journal_files f ON f.file_id=e.file_id WHERE e.event='Loadout' ORDER BY e.event_id DESC LIMIT 1"
        ).fetchone()
    )
    reference = {name: row[name] for name in ("event_id", "file_name", "line_no", "timestamp")}
    reference["sha256"] = hashlib.sha256(row["payload"].encode()).hexdigest()
    pinned = fleet.load_reference(conn, load_rules(), NOW, galactic["ships"][0]["key"], reference)
    assert pinned["status"] == "unknown" and pinned["payload"] is None
    assert pinned["reasons"] == ["equipment_unknown"]


def test_old_pin_outside_comparison_window_has_its_source_and_native_mode_proof(conn):
    add(conn, base(), start=-40 * 86400)
    original = read(conn)["selected"]
    add(conn, [("Loadout", outfit(capacity=200))], start=10, line_start=3)
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    assert pinned["status"] == "received" and pinned["capacity"] == 72
    assert pinned["at"] == original["at"]


def test_exact_pin_is_bounded_and_has_no_sql_json_or_write(conn, monkeypatch):
    add(conn, base())
    original = read(conn)["selected"]
    before = conn.total_changes
    statements = []
    conn.set_trace_callback(statements.append)
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    conn.set_trace_callback(None)
    assert pinned["status"] == "received" and conn.total_changes == before
    assert not any("json_" in query.casefold() for query in statements)
    monkeypatch.setattr(fleet, "MAX_PAYLOAD_BYTES", 1)
    refused = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    assert refused["payload"] is None and refused["reasons"] == ["read_budget_exceeded"]


def test_pin_outside_last_256_comparison_loadouts_is_received_without_scanning_their_payloads(conn):
    add(conn, base())
    original = read(conn)["selected"]
    add(conn, [("Loadout", outfit(capacity=200)) for _ in range(300)], start=10, line_start=3)
    statements = []
    conn.set_trace_callback(statements.append)
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    conn.set_trace_callback(None)
    assert pinned["capacity"] == 72 and pinned["loadout_ref"] == original["loadout_ref"]
    payload_reads = [query for query in statements if query.startswith("SELECT payload FROM journal_events")]
    assert len(payload_reads) <= fleet.MAX_REFERENCE_LOADOUTS + 6


def test_pin_refuses_truncated_native_context_instead_of_asserting_continuity(conn, monkeypatch):
    add(conn, base())
    original = read(conn)["selected"]
    monkeypatch.setattr(fleet, "MAX_CHANGES", 1)
    pinned = fleet.load_reference(conn, load_rules(), NOW, original["selection_key"], original["loadout_ref"])
    assert pinned["payload"] is None and pinned["reasons"] == ["read_budget_exceeded"]


def test_grouped_latest_and_exact_pin_share_one_native_read_and_deduplicate_sources(conn):
    add(conn, base())
    original = read(conn)["selected"]
    add(conn, [("Loadout", outfit(capacity=160)), ("Loadout", outfit(2, capacity=240))], start=10, line_start=3)
    key2 = read(conn)["current_key"]
    key, reference = original["selection_key"], original["loadout_ref"]
    statements = []
    conn.set_trace_callback(statements.append)
    batch = fleet.load_many(
        conn, load_rules(), NOW, ((key, None), (key, reference), (key, reference), (key2, None), (None, None))
    )
    conn.set_trace_callback(None)
    assert [item["capacity"] for item in batch["selections"]] == [160, 72, 72, 240, 240]
    exact_queries = [query for query in statements if "WHERE f.file_name=" in query]
    assert len(exact_queries) == 1
    payload_reads = [query for query in statements if query.startswith("SELECT payload FROM journal_events")]
    assert len(payload_reads) == len(set(payload_reads))
    assert sum("SELECT value FROM meta WHERE key='fleet:dataset_id'" in query for query in statements) == 1
    batch["selections"][1]["payload"]["CargoCapacity"] = 1
    assert batch["selections"][2]["payload"]["CargoCapacity"] == 72


def test_grouped_latest_only_preserves_the_exact_legacy_snapshot(conn):
    add(conn, base() + [("Loadout", outfit(2, capacity=240))])
    legacy = read(conn)
    grouped = fleet.load_many(conn, load_rules(), NOW, ((None, None),))
    assert grouped["snapshot"] == legacy
    assert grouped["selections"] == (legacy["selected"],)


def test_grouped_selection_outside_visible_page_is_received(conn):
    add(conn, base() + [("Loadout", outfit(identity, capacity=identity)) for identity in range(2, 105)])
    current = read(conn)
    assert len(current["ships"]) == 100 and current["ship_count"] == 104
    key = (COLLECTION, current["commander_scope"], 104, "observed_history")
    batch = fleet.load_many(conn, load_rules(), NOW, ((key, None),))
    assert batch["selections"][0]["ship"]["ship_id"] == 104
    assert batch["selections"][0]["capacity"] == 104


def test_grouped_foreign_scope_and_old_continuity_are_not_rebound(conn):
    add(conn, base())
    original = read(conn)["selected"]
    add(
        conn,
        [
            ("ShipyardNew", {"NewShipID": 1}),
            ("GameModeChange", {"GameMode": "MainGame"}),
            ("Loadout", outfit(capacity=240)),
        ],
        start=10,
        line_start=3,
    )
    current = read(conn)["current_key"]
    foreign = (COLLECTION, fleet.scope_for(COLLECTION, "OTHER_OWNER"), 1, current[3])
    batch = fleet.load_many(
        conn,
        load_rules(),
        NOW,
        ((original["selection_key"], original["loadout_ref"]), (current, None), (foreign, None)),
    )
    assert [item["status"] for item in batch["selections"]] == ["unavailable", "received", "unavailable"]
    assert batch["selections"][1]["capacity"] == 240


def test_grouped_pin_and_latest_keep_operation_out_of_main_game_equipment(conn):
    add(conn, base())
    original = read(conn)["selected"]
    add(
        conn,
        [("GameModeChange", {"GameMode": "Operation"}), ("Loadout", outfit(capacity=1000))],
        start=10,
        line_start=3,
    )
    key, reference = original["selection_key"], original["loadout_ref"]
    batch = fleet.load_many(conn, load_rules(), NOW, ((key, None), (key, reference)))
    assert [item["capacity"] for item in batch["selections"]] == [72, 72]
    assert all(not item["is_current"] for item in batch["selections"])


def test_grouped_reader_has_one_shared_byte_budget_not_one_budget_per_role(conn, monkeypatch):
    add(conn, base() + [("Loadout", outfit(2, capacity=240))])
    data = read(conn)
    keys = tuple(ship["key"] for ship in data["ships"])
    native_bytes = conn.execute("SELECT sum(length(CAST(payload AS BLOB))) FROM journal_events").fetchone()[0]
    monkeypatch.setattr(fleet, "MAX_READ_BYTES", native_bytes - 1)
    batch = fleet.load_many(conn, load_rules(), NOW, tuple((key, None) for key in keys))
    assert batch["snapshot"]["reasons"] == ["read_budget_exceeded"]
    assert all(item["payload"] is None for item in batch["selections"])


def test_grouped_source_version_change_retries_once_then_refuses_every_selection(conn):
    add(conn, base())
    key = read(conn)["current_key"]

    class Changed:
        version_reads = 0

        def execute(self, statement, params=()):
            if statement == "PRAGMA data_version":
                self.version_reads += 1
                return conn.execute("SELECT ?", (self.version_reads,))
            return conn.execute(statement, params)

    changing = Changed()
    batch = fleet.load_many(changing, load_rules(), NOW, ((key, None), (key, None)))
    assert changing.version_reads == 4 and batch["snapshot"]["reasons"] == ["source_changed"]
    assert all(item["payload"] is None and item["reasons"] == ["source_changed"] for item in batch["selections"])


@pytest.mark.parametrize(
    "requests,reason",
    [
        ((), "selection_budget_exceeded"),
        (((None, None),) * 6, "selection_budget_exceeded"),
        (((None, {"event_id": 1}),), "invalid_reference"),
        ((((COLLECTION, "owner", True, "boundary"), None),), "invalid_reference"),
    ],
)
def test_grouped_selection_budget_or_invalid_request_is_refused_before_any_sql(conn, requests, reason):
    statements = []
    conn.set_trace_callback(statements.append)
    with pytest.raises(ValueError, match=reason):
        fleet.load_many(conn, load_rules(), NOW, requests)
    conn.set_trace_callback(None)
    assert statements == []
