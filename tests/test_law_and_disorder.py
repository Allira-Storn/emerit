# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic records spanning the Law & Disorder update."""

import json

import pytest

from emerit import bgs_factions, catalog, contribution, fleet, i18n, justice, market_law, observations, score, terms
from emerit.app.engine import AppEngine
from emerit.journal import events
from emerit.journal.cargo import construction_delivery
from emerit.records import StationSighting
from emerit.storage import repo
from tests.test_bgs_factions import snapshot
from tests.test_bgs_mission_facts import RULES
from tests.test_live_cargo_replay import NOW, cargo, event, tracker


def delivery(port, **cargo):
    return {
        "event": "ColonisationContribution",
        "MarketID": port,
        "Contributions": [{"Name": f"${key}_name;", "Amount": n} for key, n in cargo.items()],
    }


def test_depot_receipts_are_distinct_from_purchases_and_faction_work(conn):
    records = [
        {"event": "Docked", "MarketID": 23, "StationName": "Supplier", "StationFaction": {"Name": "Supplier faction"}},
        {"event": "MarketBuy", "MarketID": 23, "Type": "steel", "Count": 17, "TotalCost": 34000},
        {"event": "Undocked"},
        {"event": "Docked", "StarSystem": "Origin", "SystemAddress": 100, "MarketID": 24, "StationName": "Depot Alpha"},
        delivery(24, steel=5, titanium=2),
        delivery(24, steel=3),
        delivery(25, gold=1),
        {"event": "ColonisationConstructionDepot", "MarketID": 24},
    ]
    loaded, snap = snapshot(conn, records)
    facts = loaded["bgs_facts"]
    (purchase,) = facts["events"]
    assert purchase["kind"] == "purchase" and purchase["port"] == "Supplier"
    assert purchase["assignments"][0]["amount"] == 34000
    assert facts["factions"] == [{"key": "supplierfaction", "name": "Supplier faction"}]
    assert facts["deliveries"] == [
        {
            "address": 100,
            "system": "Origin",
            "market": 24,
            "station": "Depot Alpha",
            "cargo": {"steel": 8, "titanium": 2},
        },
        {"address": None, "system": None, "market": 25, "station": None, "cargo": {"gold": 1}},
    ]
    bgs_factions.validate(snap)
    restricted = bgs_factions.subset_systems(snap, frozenset({100}))
    assert restricted["facts"]["deliveries"] == facts["deliveries"][:1]
    result = bgs_factions.report(snap, lang=i18n.lang("fr"), kind="activity_bgs")
    assert "Achats à la station" in result["embeds"][0]["description"]
    assert "Bénéfice commercial" not in result["embeds"][0]["description"]
    filtered = bgs_factions.report(snap, lang=i18n.lang("fr"), kind="activity_bgs", faction_key="supplierfaction")
    assert "Depot Alpha" not in json.dumps(filtered)
    group = next(embed for embed in result["embeds"] if embed["title"] == "Livraisons aux chantiers")
    text = json.dumps(group, ensure_ascii=False)
    assert all(part in text for part in ("Depot Alpha", "8 t", "2 t", "Chantier 25"))
    assert "34000" not in text and "Supplier" not in text


def test_station_purchases_group_actual_spending_by_faction_and_keep_unknowns(conn):
    records = [
        {"event": "Docked", "MarketID": 27, "StationName": "Example Port", "StationFaction": {"Name": "Example owner"}},
        {
            "event": "MarketBuy",
            "MarketID": 27,
            "Type": "steel",
            "Count": 18,
            "BuyPrice": 1200,
            "TotalCost": 21600,
        },
        {"event": "MarketBuy", "MarketID": 27, "Type": "gold", "Count": 13, "BuyPrice": 1950},
        {"event": "MarketBuy", "MarketID": 28, "Type": "steel", "Count": 1, "TotalCost": 900},
        {"event": "MarketBuy", "MarketID": 27, "Type": "gold", "Count": 1, "TotalCost": True},
    ]
    _, snap = snapshot(conn, records)
    facts = snap["facts"]["events"]
    assert [e["assignments"][0]["amount"] for e in facts] == [21600, 25350, 900, None]
    assert facts[2]["assignments"][0]["faction_name"] is None
    language = i18n.lang("fr")
    report = bgs_factions.report(snap, lang=language, kind="activity_bgs", faction_key="exampleowner")
    content = report["embeds"][0]["description"]
    assert "Achats à la station" in content and "46950" in "".join(content.split())
    assert "900" not in content and "Crans favorables" not in content
    assert "Montants inconnus" in content


def test_only_the_active_commander_contributes_to_the_personal_report(conn):
    records, owners = [], []
    for owner, suffix, spend in (("pilot-a", "A", 5500), ("pilot-b", "B", 8000)):
        records.extend(
            [
                {"event": "LoadGame"},
                {"event": "Location", "SystemAddress": 100, "StarSystem": "Origin"},
                {
                    "event": "Docked",
                    "MarketID": 22,
                    "StationName": "Port " + suffix,
                    "StationFaction": {"Name": "Owner " + suffix},
                },
                {"event": "MarketBuy", "MarketID": 22, "TotalCost": spend},
                delivery(22, steel=3),
            ]
        )
        owners.extend([owner] * 5)
    records += [{"event": "MarketBuy", "MarketID": 22, "TotalCost": 2000}, delivery(22, gold=45)]
    _, before = snapshot(conn, records)
    conn.executemany(
        "UPDATE journal_events SET commander_scope=? WHERE line_no=?", [(owner, i) for i, owner in enumerate(owners, 2)]
    )
    from tests.test_bgs_mission_facts import NOW as recap_now

    result = contribution.load_recap(
        conn, RULES, power="Aisling Duval", faction=None, squad=(), period="today", now=recap_now
    )
    snap = {**before, "facts": result["bgs_facts"]}
    bgs_factions.validate(snap)
    events = snap["facts"]["events"]
    assert [(e["port"], e["assignments"][0]["amount"]) for e in events] == [("Port B", 8000)]
    assert [d["cargo"] for d in snap["facts"]["deliveries"]] == [{"steel": 3}]
    report = bgs_factions.report(snap, lang=i18n.lang("fr"), kind="activity_bgs")
    assert "Port A" not in json.dumps(report) and "Owner A" not in json.dumps(report)


def test_one_market_groups_historical_depot_receipts_and_excludes_carrier_shopping(conn):
    records = [
        delivery(44, steel=2),
        {
            "event": "Docked",
            "MarketID": 44,
            "StarSystem": "Origin",
            "SystemAddress": 100,
            "StationName": "Example Depot",
        },
        delivery(44, steel=3),
        {
            "event": "Docked",
            "MarketID": 45,
            "StationName": "Example Carrier",
            "StationType": "SquadronCarrier",
            "StationFaction": {"Name": "Private Carrier"},
        },
        {"event": "MarketBuy", "MarketID": 45, "TotalCost": 7300},
    ]
    _, data = snapshot(conn, records)
    deliveries = bgs_factions.subset_systems(data, frozenset({100}))["facts"]["deliveries"]
    assert len(deliveries) == 1 and deliveries[0]["cargo"] == {"steel": 5}
    assert data["facts"]["events"] == []


def test_replayed_delivery_respects_journal_line_order_and_remaining_cargo(settings, conn):
    conn.execute("INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'sample.log','2026-10-07')")
    handin = event(2, "ColonisationContribution", **{k: v for k, v in delivery(22, iridium=3).items() if k != "event"})
    for line, item in ((1, cargo(1, 20)), (3, cargo(2, 17)), (2, handin)):
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at) "
            "VALUES(1,?,0,?,?,?,?)",
            (line, item["timestamp"], item["event"], json.dumps(item), item["timestamp"]),
        )
    conn.commit()
    live = tracker(settings)
    live.seed_from_database(conn)
    assert live.snapshot(NOW)["hold"] == {"iridium": 17}
    assert construction_delivery(delivery(22, iridium=True)) == {}


@pytest.mark.parametrize(
    ("version", "security", "government"),
    [("4.4.0", "anarchy", "Anarchy"), ("4.5.0", "uncontrolled", "Criminal"), (None, "unversioned", "Anarchy")],
)
def test_security_and_government_follow_the_recorded_client_version(conn, version, security, government):
    at = "2026-12-10T09:00:00Z"
    repo.upsert_system(conn, 12, "Example", 0, 0, 0, at)
    data = {"SystemGovernment": "$government_Anarchy;", "SystemSecurity": "$GALAXY_MAP_INFO_state_anarchy;"}
    for operation, args in observations.faction_ops(data, 12, at, game_version=version):
        operation(conn, *args)
    found = conn.execute("SELECT security,government FROM systems WHERE system_address=12").fetchone()
    assert terms.canonical("security", found[0]) == security
    assert found[1] == government
    repo.set_system_security(conn, 12, "High", "2026-11-01T10:00:00Z")
    assert conn.execute("SELECT security FROM systems WHERE system_address=12").fetchone()[0] == found[0]


def test_statistics_are_private_and_deltas_restart_after_reset(conn):
    rows = [
        ("LoadGame", {}, "Pilot A"),
        ("Statistics", {"Crime": {"PP2_Fines": 35}}, "Pilot A"),
        ("LoadGame", {}, "Pilot B"),
        ("Statistics", {"Crime": {"PP2_Fines": 7}}, "Pilot B"),
        ("Statistics", {"Crime": {"PP2_Fines": 1}}, "Pilot B"),
        ("Statistics", {"Crime": {"PP2_Fines": 3}}, "Pilot B"),
    ]
    conn.execute("INSERT INTO journal_files(file_id,file_name,first_seen_at) VALUES(1,'sample.log','2026-12-10')")
    for line, (kind, body, owner) in enumerate(rows, 1):
        at = f"2026-12-10T09:00:0{line}Z"
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at,commander_scope) "
            "VALUES(1,?,0,?,?,?,?,?)",
            (line, at, kind, json.dumps(body), at, owner),
        )
    recap = justice.private_recap(conn, "2026-12-10", "2026-12-11")
    assert recap["fields"]["PP2_Fines"] == {
        "value": 3,
        "base": 1,
        "at": "2026-12-10T09:00:06Z",
        "from": "2026-12-10T09:00:05Z",
    }
    sample = events.redact(
        {"event": "Statistics", "Crime": {"PP2_Fines": 1, "System": "Private"}, "Bank_Account": {"Value": 25}}
    )
    assert sample["Crime"] == {"PP2_Fines": 1} and "Bank_Account" not in sample
    assert justice.faction_issuers(
        {
            "Jurisdictions": [
                {"Type": "Power", "Name": "Example Power"},
                {"Type": "Faction", "Name": "Example Faction"},
                {"Type": "Faction", "Name": "$faction_PilotsFederation;"},
            ]
        }
    ) == ["Example Faction"]


def test_sale_evidence_keeps_market_channel_and_legality_separate():
    stolen = {"StolenGoods": True, "IllegalGoods": False, "BlackMarket": False}
    assert market_law.sale(stolen, "criminal", None)["effect"] == "criminal_open"
    illegal = {"StolenGoods": False, "IllegalGoods": True, "BlackMarket": True}
    assert market_law.sale(illegal, "lawful", "Example")["supplier"] == "Example"
    assert market_law.sale(illegal, "criminal", "Example")["effect"] == "criminal_black"
    flags = {"BlackMarket": False, "StolenGoods": False}
    assert market_law.sale_legality(flags, "2026-12-10") is None
    assert market_law.sale_legality({**flags, "IllegalGoods": False}, "2026-12-10") is True
    assert market_law.sale_legality(illegal, "2026-12-10") is False
    assert not RULES.power_kills.legacy_reward("2026-12-01", "4.5.0")


def test_migration_protects_existing_services_until_a_new_snapshot(conn):
    latest = "2026-12-10T18:00:00Z"
    sighting = StationSighting(
        19, None, None, "Station", None, None, None, None, ["UnderworldContact"], False, False, latest, "eddn"
    )
    repo.upsert_station(conn, sighting)
    conn.execute("UPDATE stations SET services_at=NULL WHERE market_id=19")
    sighting.seen_at, sighting.services = "2026-12-01T10:00:00Z", []
    repo.upsert_station(conn, sighting)
    row = conn.execute("SELECT services,services_at FROM stations WHERE market_id=19").fetchone()
    assert json.loads(row[0]) == ["UnderworldContact"] and row[1] is None
    sighting.seen_at = "2026-12-11T08:00:00Z"
    repo.upsert_station(conn, sighting)
    row = conn.execute("SELECT services,services_at FROM stations WHERE market_id=19").fetchone()
    assert json.loads(row[0]) == [] and row[1] == sighting.seen_at


def test_forecast_filters_enemy_affiliation_and_historical_crime_awards():
    enemy = {
        "victim_power": "Aisling Duval",
        "controlling_power": "Aisling Duval",
        "victim_rank": "Deadly",
        "pp_activity": "undermining",
        "system_address": 12,
        "murder": 0,
        "merits": 800,
        "killed_at": "2026-12-10",
        "game_version": "4.5.0",
    }
    history = {**enemy, "merits": 545, "murder": 1, "game_version": "4.4.0"}
    units, _, _, current = score._power_kill_units(
        [
            history,
            enemy,
            {**enemy, "victim_power": "Zachary Hudson", "merits": 2500},
            {**enemy, "murder": 1, "merits": 5000},
        ],
        RULES,
    )
    assert units["undermining"] == (100.0, 1) and (None, "undermining") in current


def test_ship_and_loadout_history_distinguish_mines_from_the_drive():
    from emerit.ship_weapons import profile_from_loadout
    from tests.test_ship_weapons import loadout

    equipment = [
        {"Slot": "MediumHardpoint1", "Item": "Hpt_FSDDestabiliserMineLauncher_Fixed_Medium"},
        {"Slot": "TinyHardpoint1", "Item": "Hpt_ScanJammer_Size0_Class1"},
        {"Slot": "TinyHardpoint2", "Item": "Hpt_ManifestScanNeutraliser"},
        {"Slot": "Slot02_Size2", "Item": "Int_SilentRunning_MkII_Size2_Class3"},
    ]
    profile = profile_from_loadout(loadout(equipment, ship="mediumsmuggler01"), RULES.combat)
    assert profile["weapon_count"] == 1 and profile["total_nominal_dps"] is None
    assert catalog.ship_name("mediumsmuggler01") == "Copperhead"
    drive = {"Item": "int_hyperdrive_size5_class5", "Slot": "FrameShiftDrive"}
    mine = {"Item": "Hpt_FSDDestabiliserMineLauncher_Fixed_Medium", "Slot": "MediumHardpoint1"}
    base = {"Ship": "mediumsmuggler01", "Modules": [drive]}
    assert fleet.travel_signature(base) == fleet.travel_signature({**base, "Modules": [drive, mine]})


def test_updated_rules_can_be_rendered(settings):
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    assert engine.rules_document_for_ui(lang=i18n.lang("en"))
