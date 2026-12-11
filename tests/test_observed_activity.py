"""Discriminate native admission, immutable bounded receipts and cheap current reads."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta

import pytest

from emerit import observed_activity as oa
from emerit.app import live as live_module
from emerit.config import Settings
from emerit.journal.events import JournalContext, build_row, should_retain
from emerit.rules import load_rules
from emerit.storage import db, repo, schema

NOW = datetime(2026, 10, 12, 12, tzinfo=UTC)
ADDRESS = 880001


def test_cargo_without_a_received_hull_stays_unknown_until_a_new_anchor(tracker):
    unqualified = live_module.LiveTracker(tracker.settings, load_rules(), clock=lambda: NOW)
    feed(
        unqualified,
        [
            event("Location", 10, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
            event("Loadout", 11, CargoCapacity=8, Modules=[]),
            event("Cargo", 12, Vessel="Ship", Count=0, Inventory=[]),
        ],
    )
    before = unqualified.activity_snapshot()
    assert before.context.configuration is not None
    assert before.context.ship is None and before.context.ship_id is None
    assert before.cargo.count == 0 and not before.cargo_current
    feed(unqualified, [event("Loadout", 13, Ship="python", ShipID=7, CargoCapacity=8, Modules=[])])
    assert not unqualified.activity_snapshot().cargo_current
    feed(unqualified, [event("Cargo", 14, Vessel="Ship", Count=0, Inventory=[])])
    assert unqualified.activity_snapshot().cargo_current


def event(name, second, **fields):
    return {
        "timestamp": (NOW - timedelta(seconds=500 - second)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event": name,
        **fields,
    }


def feed(tracker, events):
    """Use real retention and normalized rows; direct feed_events is not admission proof."""
    context = getattr(tracker, "_test_journal_context", None)
    if context is None:
        context = tracker._test_journal_context = JournalContext()
    return tracker.feed_rows(rows(events, context=context))


def rows(events, *, context=None):
    context = context if context is not None else JournalContext()
    rows = []
    for index, payload in enumerate(events):
        context.update(payload)
        if should_retain(payload):
            row = build_row(payload, index + 1, index, context)
            if row is not None:
                rows.append(row)
    return rows


@pytest.fixture
def tracker(tmp_path):
    journals = tmp_path / "invented-journals"
    journals.mkdir()
    settings = Settings(
        journal_dir=journals,
        data_dir=tmp_path / "invented-data",
        jobs_enabled=False,
        eddn_enabled=False,
        offline_mode=True,
        update_check=False,
    )
    result = live_module.LiveTracker(settings, load_rules(), clock=lambda: NOW)
    feed(
        result,
        [
            event("LoadGame", 0, Ship="python", ShipID=7),
            event(
                "Location",
                1,
                StarSystem="Synthetic Alpha",
                SystemAddress=ADDRESS,
                StarPos=[0.0, 0.0, 0.0],
                ControllingPower="Arissa Lavigny-Duval",
                PowerplayState="Fortified",
                Docked=False,
            ),
            event("Loadout", 2, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]),
            event("Cargo", 3, Vessel="Ship", Count=0, Inventory=[]),
        ],
    )
    return result


PRODUCERS = {
    "MiningRefined": {"Type": "platinum"},
    "ProspectedAsteroid": {"Materials": [{"Name": "platinum", "Proportion": 15.0}], "Content": "High"},
    "LaunchDrone": {"Type": "Prospector"},
    "MarketBuy": {"Type": "platinum", "Count": 3, "TotalCost": 3600, "BuyPrice": 1200, "MarketID": 1001},
    "MarketSell": {"Type": "platinum", "Count": 1, "TotalSale": 57000, "SellPrice": 57000, "MarketID": 1001},
    "Bounty": {
        "TotalReward": 1000,
        "VictimFaction": "Invented faction",
        "Target": "sidewinder",
        "Rewards": [{"Faction": "Invented faction", "Reward": 1000}],
    },
    "ShipTargeted": {"TargetLocked": True, "ScanStage": 3, "Ship": "sidewinder", "PilotRank": "Expert"},
    "DataScanned": {"Type": "DataLink"},
    "HoloscreenHacked": {"PowerBefore": "Li Yong-Rui"},
    "CommitCrime": {"CrimeType": "murder", "Faction": "Invented faction", "Victim": "Invented pilot"},
    "ColonisationContribution": {"MarketID": 1001, "Contributions": [{"Name": "$steel_name;", "Amount": 3}]},
    "PowerplayDeliver": {"Power": "Arissa Lavigny-Duval", "Type": "politicalprisoners", "Count": 3},
    "SellExplorationData": {"BaseValue": 1000, "TotalEarnings": 1000, "Systems": ["Invented survey"]},
    "MultiSellExplorationData": {"BaseValue": 1000, "TotalEarnings": 1000, "Discovered": []},
    "SellOrganicData": {"BioData": [{"Genus": "Invented", "Species": "Invented", "Value": 1000, "Bonus": 0}]},
    "SearchAndRescue": {"Name": "occupiedcryopod", "Count": 1, "Reward": 1000},
    "MissionCompleted": {"MissionID": 1, "Name": "Mission_Donation_name", "Donated": 1000, "Reward": 0},
    "RedeemVoucher": {"Type": "bounty", "Amount": 1000},
    "FactionKillBond": {"AwardingFaction": "Invented", "VictimFaction": "Invented rival", "Reward": 1000},
    "CapShipBond": {"AwardingFaction": "Invented", "VictimFaction": "Invented rival", "Reward": 1000},
    "CommunityGoalReward": {"CGID": 1, "Name": "Invented goal", "Reward": 1000},
}


@pytest.mark.parametrize("name", PRODUCERS)
def test_actions_require_their_native_producer(tracker, name):
    feed(tracker, [event(name, 20, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS, **PRODUCERS[name])])
    received = tracker.activity_snapshot()
    assert set(PRODUCERS) == oa.ACTION_EVENTS
    assert len(received.actions) == 1 and received.actions[0].event == name
    assert received.actions[0].at == NOW - timedelta(seconds=480)
    assert received.actions[0].source.scope.startswith("live:")
    assert received.actions[0].source.order is None
    assert received.current(ADDRESS)
    with pytest.raises(FrozenInstanceError):
        received.actions[0].quantity = 99


@pytest.mark.parametrize(
    "name,fields",
    [
        ("Bounty", {"TotalReward": 0}),
        ("SellExplorationData", {"BaseValue": 0}),
        ("SearchAndRescue", {"Reward": 0}),
        ("CommitCrime", {"CrimeType": "assault"}),
        ("ShipTargeted", {"ScanStage": 2}),
    ],
)
def test_refused_business_or_retention_does_not_create_an_action(tracker, name, fields):
    feed(tracker, [event(name, 20, **fields)])
    assert tracker.activity_snapshot().actions == ()


def test_native_fallback_is_not_a_received_quantity(tracker):
    feed(tracker, [event("PowerplayDeliver", 20, Power="Arissa Lavigny-Duval", Type="politicalprisoners")])
    assert tracker._deriver.handins[-1].items == 1
    assert tracker.activity_snapshot().actions[0].quantity is None
    feed(tracker, [event("MarketSell", 21, Type="platinum")])
    assert tracker._deriver.sales[-1].tons == 0
    assert tracker.activity_snapshot().actions[0].quantity is None


def test_snapshot_getter_never_uses_the_legacy_snapshot_or_file_reader(tracker, monkeypatch):
    feed(tracker, [event("MarketBuy", 20, **PRODUCERS["MarketBuy"])])
    expected = tracker.activity_snapshot()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("new activity read performed legacy work")

    monkeypatch.setattr(tracker, "snapshot", forbidden)
    monkeypatch.setattr(tracker, "_refresh_hold", forbidden)
    monkeypatch.setattr(live_module, "read_cargo_snapshot", forbidden)
    for _ in range(8):
        assert tracker.activity_snapshot() is expected


def test_future_replay_and_presence_do_not_redate_the_latest_action(tracker):
    feed(tracker, [event("MarketBuy", 20, **PRODUCERS["MarketBuy"])])
    action = tracker.activity_snapshot().actions
    feed(tracker, [event("MarketSell", 19, **PRODUCERS["MarketSell"])])
    assert tracker.activity_snapshot().actions == action
    future = event("MarketSell", 21, **PRODUCERS["MarketSell"])
    future["timestamp"] = (NOW + timedelta(hours=1)).isoformat()
    feed(tracker, [future])
    tracker.saw(NOW.isoformat())
    assert tracker.activity_snapshot().actions == action


def test_equal_dates_keep_distinct_local_actions_and_bounded_ambiguity(tracker):
    for _ in range(5):
        feed(tracker, [event("MarketBuy", 20, **PRODUCERS["MarketBuy"])])
    received = tracker.activity_snapshot()
    assert len(received.actions) == 4 and not received.complete
    assert len({action.source.identity for action in received.actions}) == 4
    assert not received.current(ADDRESS)


def test_an_explicit_source_order_resolves_a_tie_without_a_business_priority():
    context = oa.Context(visit=1, address=ADDRESS, active=True)
    a = oa.Action("MarketBuy", NOW, oa.Source("sql", 1, (1,)), context, "cargo")
    b = oa.Action("MarketSell", NOW, oa.Source("sql", 2, (2,)), context, "sales")
    result = oa.receive_action(oa.receive_action(oa.Snapshot(context=context), b), a)
    assert result.actions == (b,)


def test_returning_to_a_system_does_not_reactivate_its_old_visit(tracker):
    feed(tracker, [event("MarketBuy", 20, **PRODUCERS["MarketBuy"])])
    action = tracker.activity_snapshot().actions[0]
    feed(
        tracker,
        [
            event("FSDJump", 21, StarSystem="Synthetic Beta", SystemAddress=ADDRESS + 1),
            event("FSDJump", 22, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
        ],
    )
    received = tracker.activity_snapshot()
    assert received.actions[0] == action and not received.current(ADDRESS)


def test_loadout_changes_do_not_rebind_old_cargo_to_a_new_configuration(tracker):
    before = tracker.activity_snapshot().cargo
    feed(tracker, [event("Loadout", 20, Ship="python", ShipID=7, CargoCapacity=0, Modules=[])])
    received = tracker.activity_snapshot()
    assert received.context.capacity == 0 and received.cargo == before and not received.cargo_current
    feed(tracker, [event("Cargo", 21, Vessel="Ship", Count=0, Inventory=[])])
    received = tracker.activity_snapshot()
    assert received.cargo_current and received.cargo.count == 0 and received.cargo.contents == ()


def test_full_ship_and_srv_cargo_are_not_refined_history_or_limpets(tracker):
    feed(
        tracker,
        [
            event("Cargo", 20, Vessel="Ship", Count=8, Inventory=[{"Name": "platinum", "Count": 8}]),
            event("MiningRefined", 21, Type="iridium"),
        ],
    )
    received = tracker.activity_snapshot()
    assert received.cargo.count == 8 and received.cargo.contents == (("platinum", 8),)
    assert received.actions[0].commodity == "iridium"
    feed(tracker, [event("Cargo", 22, Vessel="SRV", Count=4, Inventory=[])])
    assert tracker.activity_snapshot().cargo == received.cargo


def test_shutdown_closes_the_native_session_without_claiming_continuous_work(tracker):
    feed(tracker, [event("MiningRefined", 20, Type="platinum"), event("Shutdown", 21)])
    received = tracker.activity_snapshot()
    assert received.session is not None and not received.session.open
    assert received.session.ended_at is not None and not received.current(ADDRESS)
    assert received.actions[0].event == "MiningRefined"


def test_an_exception_from_the_native_feed_does_not_admit_an_action(tracker, monkeypatch):
    before = tracker.activity_snapshot()

    def fail(_event):
        raise RuntimeError("invented producer failure")

    monkeypatch.setattr(tracker._deriver, "feed", fail)
    with pytest.raises(RuntimeError):
        feed(tracker, [event("MarketBuy", 20, **PRODUCERS["MarketBuy"])])
    assert tracker.activity_snapshot().actions == before.actions
    assert tracker.activity_snapshot().cargo == before.cargo


def test_oversized_or_unqualified_data_cannot_replace_a_received_fact():
    stamp = "2026-10-12T12:00:00Z"
    raw = '{"event":"MarketBuy","timestamp":"' + stamp + '","note":"' + "x" * oa.MAX_BYTES + '"}'
    assert oa.payload(raw, "MarketBuy", stamp, NOW, timedelta(minutes=15)) is None
    assert (
        oa.payload('{"event":"MarketBuy","timestamp":"' + stamp + '"}', "MarketBuy", stamp, NOW, timedelta(minutes=15))
        is not None
    )
    assert oa.integer(True) is None and oa.number(float("nan")) is None
    context = oa.Context(address=ADDRESS, active=True)
    fact = oa.Action("MarketBuy", NOW, oa.Source("live", 1), context, "cargo")
    received = oa.receive_action(oa.Snapshot(), fact)
    assert replace(received, complete=False).actions == (fact,)


@pytest.mark.parametrize(
    "anchor,fields",
    [
        ("LoadGame", {"Ship": "python", "ShipID": 7}),
        ("ShipyardSwap", {"ShipType": "python", "ShipID": 8}),
        ("ShipyardNew", {"ShipType": "python", "ShipID": 8}),
        ("Died", {}),
        ("GameModeChange", {"GameMode": "Operation"}),
        ("Synthesis", {"Name": "Ammo", "Materials": []}),
    ],
)
def test_context_anchors_retire_current_certainty_without_erasing_the_action(tracker, anchor, fields):
    feed(tracker, [event("MarketBuy", 20, **PRODUCERS["MarketBuy"])])
    before = tracker.activity_snapshot().actions
    feed(tracker, [event(anchor, 21, **fields)])
    received = tracker.activity_snapshot()
    assert received.actions == before and not received.current(ADDRESS) and not received.cargo_current


@pytest.mark.parametrize("capacity", [None, False, "8", -1])
def test_missing_or_coerced_capacity_never_uses_the_deriver_fallback(tracker, capacity):
    feed(tracker, [event("Loadout", 20, Ship="python", ShipID=7, CargoCapacity=capacity, Modules=[])])
    assert tracker._deriver.capacity == 8
    assert tracker.activity_snapshot().context.capacity is None


def test_same_model_other_ship_id_loses_location_and_old_cargo(tracker):
    feed(tracker, [event("Loadout", 20, Ship="python", ShipID=8, CargoCapacity=8, Modules=[])])
    received = tracker.activity_snapshot()
    assert received.context.ship_id == 8 and received.context.address is None
    assert not received.cargo_current


def test_unordered_file_at_configuration_second_cannot_certify_new_cargo():
    source = oa.Source("live", 4)
    context = oa.Context(
        visit=1,
        address=ADDRESS,
        active=True,
        ship="python",
        ship_id=7,
        configuration=source,
        configuration_at=NOW,
        capacity=8,
    )
    base = oa.Snapshot(context=context)
    file_receipt = oa.receive_cargo(base, 0, {}, NOW, ordered=False)
    assert file_receipt.cargo.count == 0 and not file_receipt.cargo_current
    ordered = oa.receive_cargo(file_receipt, 0, {}, NOW)
    assert ordered.cargo_current and ordered.cargo.contents == ()


def test_new_data_tail_is_admitted_after_native_assignment_retraction(tracker):
    # The native classifier first assigns these payments, then the data sale reclaims them.
    feed(
        tracker,
        [
            event("PowerplayMerits", 20, Power="Arissa Lavigny-Duval", MeritsGained=3600),
            event("PowerplayMerits", 21, Power="Arissa Lavigny-Duval", MeritsGained=3600),
        ],
    )
    before = len(tracker._deriver.handins)
    assert before > 0
    feed(
        tracker,
        [
            event(
                "MultiSellExplorationData",
                22,
                BaseValue=8998500,
                TotalEarnings=8998500,
                Discovered=[{"SystemName": "Invented", "NumBodies": 9}],
            )
        ],
    )
    received = tracker.activity_snapshot().actions[0]
    assert received.event == "MultiSellExplorationData" and received.admission == "handins"
    assert tracker._deriver.handins[-1].event_id == tracker._counter
    assert len(tracker._deriver.handins) <= before


def test_bounded_seed_uses_actual_sql_identity_and_declares_the_cut_window(tracker):
    tracker.settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(tracker.settings.db_path)
    try:
        schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_journal_rows(
            conn,
            "Journal.invented.log",
            rows(
                [
                    event("Loadout", 0, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]),
                    event("Location", 1, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
                    event("MarketBuy", 20, **PRODUCERS["MarketBuy"]),
                    event("MarketSell", 20, **PRODUCERS["MarketSell"]),
                ]
            ),
        )
        conn.commit()
        seeded = live_module.LiveTracker(tracker.settings, load_rules(), clock=lambda: NOW)
        assert seeded.seed_from_database(conn, limit=2) == 3
        received = seeded.activity_snapshot()
        expected = conn.execute("SELECT event_id FROM journal_events WHERE event='MarketSell'").fetchone()[0]
        assert received.actions[0].source == oa.Source("sql", expected, (expected,))
        assert len(received.actions) == 1 and not received.complete
        assert received.context.capacity is None and not received.cargo_current
    finally:
        conn.close()


def test_old_action_or_different_row_system_does_not_inherit_a_new_visit(tracker):
    feed(tracker, [event("FSDJump", 30, StarSystem="Synthetic Beta", SystemAddress=ADDRESS + 1)])
    old = event("MarketBuy", 20, **PRODUCERS["MarketBuy"])
    tracker.feed_rows(rows([old], context=JournalContext(ADDRESS, "Synthetic Alpha")))
    received = tracker.activity_snapshot()
    assert received.actions[0].context.address == ADDRESS and not received.current(ADDRESS + 1)
    new = event("MarketBuy", 31, **PRODUCERS["MarketBuy"])
    tracker.feed_rows(rows([new], context=JournalContext(ADDRESS, "Synthetic Alpha")))
    assert tracker.activity_snapshot().actions[0].context.address == ADDRESS
    assert not tracker.activity_snapshot().current(ADDRESS + 1)


def test_synthesis_then_a_new_purchase_still_has_unknown_configuration(tracker):
    feed(tracker, [event("Synthesis", 20, Name="Ammo", Materials=[]), event("MarketBuy", 21, **PRODUCERS["MarketBuy"])])
    assert not tracker.activity_snapshot().current(ADDRESS)
    assert tracker.activity_snapshot().actions[0].context.configuration is None


def test_old_malformed_loadout_does_not_retire_the_fresh_configuration(tracker):
    before = tracker.activity_snapshot().context
    malformed = replace(rows([event("Loadout", 0, Ship="python", ShipID=7)])[0], payload="not json")
    tracker.feed_rows([malformed])
    assert tracker.activity_snapshot().context == before and not tracker.activity_snapshot().complete


def test_colliding_explicit_order_does_not_make_iteration_a_priority():
    a = oa.Action("MarketBuy", NOW, oa.Source("sql", 1, (5,)), oa.Context(), "cargo")
    b = replace(a, event="MarketSell", source=oa.Source("sql", 2, (5,)))
    result = oa.receive_action(oa.receive_action(oa.Snapshot(), a), b)
    assert result.actions == (a, b) and not result.complete


@pytest.mark.parametrize("references", [[], [oa.Source("sql", 1, (1,)), oa.Source("sql", 2, (2,))]])
def test_misaligned_optional_source_references_declare_partial_coverage(tracker, references):
    tracker.feed_rows(
        rows([event("MarketBuy", 20, **PRODUCERS["MarketBuy"])], context=JournalContext(ADDRESS, "Synthetic Alpha")),
        source_refs=references,
    )
    assert len(tracker.activity_snapshot().actions) == 1 and not tracker.activity_snapshot().complete


def test_fractional_native_mining_receipt_and_received_operation_context(tracker):
    fractional = event("MiningRefined", 20, Type="platinum")
    fractional["timestamp"] = "2026-10-12T11:52:00.125+00:00"
    feed(tracker, [fractional])
    received = tracker.activity_snapshot()
    assert received.actions[0].at.microsecond == 125000 and received.actions[0].admission == "session"
    mode = event("GameModeChange", 21, GameMode="Operation")
    assert should_retain(mode) and len(rows([mode])) == 1
    feed(tracker, [mode, event("FactionKillBond", 22, Reward=1000)])
    received = tracker.activity_snapshot()
    assert tracker._deriver.operation
    assert received.actions[0].context.mode == "Operation" and received.actions[0].context.address is None


def test_carrier_arrival_is_a_new_native_visit_before_the_next_action(tracker):
    feed(
        tracker,
        [
            event("MarketBuy", 20, **PRODUCERS["MarketBuy"]),
            event("CarrierJump", 21, StarSystem="Synthetic Beta", SystemAddress=ADDRESS + 1),
            event("MarketBuy", 22, **PRODUCERS["MarketBuy"]),
        ],
    )
    received = tracker.activity_snapshot()
    assert received.context.address == ADDRESS + 1 and received.actions[0].context.address == ADDRESS + 1
    assert received.current(ADDRESS + 1) and not received.current(ADDRESS)


@pytest.mark.parametrize(
    "ignored,fields",
    [
        ("Cargo", {"Vessel": "SRV", "Count": 4, "Inventory": []}),
        ("MarketBuy", {"Type": "platinum", "Count": "4"}),
        ("MarketSell", {"Type": "platinum"}),
    ],
)
def test_ignored_cargo_at_configuration_second_never_rebinds_the_old_ship_receipt(tracker, ignored, fields):
    feed(tracker, [event("Cargo", 20, Vessel="Ship", Count=3, Inventory=[{"Name": "platinum", "Count": 3}])])
    cargo = tracker.activity_snapshot().cargo
    feed(
        tracker,
        [event("Loadout", 21, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]), event(ignored, 21, **fields)],
    )
    received = tracker.activity_snapshot()
    assert received.cargo == cargo and not received.cargo_current
    assert tracker.cargo_count == 3  # The historical cargo owner remains unchanged.


def test_a_delta_after_new_configuration_does_not_recertify_its_old_baseline(tracker):
    feed(
        tracker,
        [
            event("Loadout", 20, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]),
            event("MarketBuy", 21, **PRODUCERS["MarketBuy"]),
        ],
    )
    assert tracker.cargo_count == 3
    assert tracker.activity_snapshot().cargo.count == 3 and not tracker.activity_snapshot().cargo_current
    feed(tracker, [event("Cargo", 22, Vessel="Ship", Count=3, Inventory=[{"Name": "platinum", "Count": 3}])])
    assert tracker.activity_snapshot().cargo_current


def test_zero_bounty_with_listed_reward_is_refused_by_the_actual_native_owner(tracker):
    feed(tracker, [event("Bounty", 20, TotalReward=0, Rewards=[{"Faction": "Invented", "Reward": 1000}])])
    assert tracker._deriver.bounties == [] and tracker.activity_snapshot().actions == ()
    feed(tracker, [event("Bounty", 21, Rewards=[{"Faction": "Invented", "Reward": 1000}])])
    assert tracker._deriver.bounties[-1].amount == 1000
    assert tracker.activity_snapshot().actions[0].credits is None


def test_partial_coverage_changes_the_visible_snapshot_revision(tracker):
    before = tracker.activity_snapshot()
    malformed = replace(rows([event("MarketBuy", 20)])[0], payload="not json")
    tracker.feed_rows([malformed])
    received = tracker.activity_snapshot()
    assert not received.complete and received.revision > before.revision


def test_fresh_invalid_anchor_dates_uncertainty_and_older_valid_context_cannot_revive_it(tracker):
    invalid = replace(rows([event("Loadout", 30, Ship="python", ShipID=7)])[0], payload="not json")
    tracker.feed_rows([invalid])
    uncertain = tracker.activity_snapshot().context
    assert uncertain.at == NOW - timedelta(seconds=470) and uncertain.configuration is None
    feed(
        tracker,
        [
            event("Location", 20, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
            event("Loadout", 25, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]),
            event("MarketBuy", 31, **PRODUCERS["MarketBuy"]),
        ],
    )
    assert tracker.activity_snapshot().context == uncertain
    assert not tracker.activity_snapshot().current(ADDRESS)


def test_fractional_scan_stage_is_not_a_complete_received_integer_stage(tracker):
    raw = event("ShipTargeted", 20, TargetLocked=True, ScanStage=3.0, Ship="sidewinder")
    assert should_retain(raw)  # The native retention contract stays unchanged.
    feed(tracker, [raw])
    assert tracker._deriver.handins[-1].kind == "ship_scan"
    assert tracker.activity_snapshot().actions == ()


@pytest.mark.parametrize(
    "name,fields",
    [
        ("SellExplorationData", {"BaseValue": 1000.9, "Systems": ["Invented"]}),
        ("SearchAndRescue", {"Reward": 1000.9, "Name": "occupiedcryopod", "Count": 1}),
        ("MarketSell", {"Type": "platinum", "Count": 1, "TotalSale": 1000.9}),
    ],
)
def test_native_monetary_coercions_are_not_new_received_amounts(tracker, name, fields):
    feed(tracker, [event(name, 20, **fields)])
    assert tracker.activity_snapshot().actions[0].event == name
    assert tracker.activity_snapshot().actions[0].credits is None


@pytest.mark.parametrize(
    "anchor,fields",
    [
        ("Synthesis", {"Name": "Ammo", "Materials": []}),
        ("ShipyardSwap", {"ShipType": "python", "ShipID": 8}),
        ("ShipyardNew", {"ShipType": "python", "ShipID": 8}),
    ],
)
def test_startup_does_not_certify_anchors_omitted_by_the_unchanged_native_seed(tracker, anchor, fields):
    tracker.settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(tracker.settings.db_path)
    try:
        schema.initialize(conn)
        packet = [
            event("Loadout", 0, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]),
            event("Location", 1, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
            event(anchor, 20, **fields),
            event("MarketBuy", 21, **PRODUCERS["MarketBuy"]),
        ]
        assert should_retain(packet[2])
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_journal_rows(conn, "Journal.invented-startup.log", rows(packet))
        conn.commit()
        seeded = live_module.LiveTracker(tracker.settings, load_rules(), clock=lambda: NOW)
        assert seeded.seed_from_database(conn) == 3  # Native RELEVANT_EVENTS window remains unchanged.
        received = seeded.activity_snapshot()
        assert received.context.address == ADDRESS and received.context.ship is None
        assert received.context.configuration is None and received.context.capacity is None
        assert not received.complete and not received.current(ADDRESS) and not received.cargo_current
        assert seeded._deriver.capacity == 8
        feed(
            seeded,
            [
                event("Location", 30, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
                event("Loadout", 31, Ship="python", ShipID=8, CargoCapacity=8, Modules=[]),
                event("Cargo", 32, Vessel="Ship", Count=0, Inventory=[]),
                event("MarketBuy", 33, **PRODUCERS["MarketBuy"]),
            ],
        )
        assert seeded.activity_snapshot().current(ADDRESS) and seeded.activity_snapshot().cargo_current
    finally:
        conn.close()


def test_an_older_bounded_sql_seed_cannot_retire_a_newer_live_configuration(tracker):
    tracker.settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(tracker.settings.db_path)
    before = tracker.activity_snapshot().context
    try:
        schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        repo.insert_journal_rows(
            conn,
            "Journal.invented-old-seed.log",
            rows(
                [
                    event("Loadout", -40, Ship="python", ShipID=7, CargoCapacity=8, Modules=[]),
                    event("Location", -30, StarSystem="Synthetic Alpha", SystemAddress=ADDRESS),
                    event("MarketBuy", -20, **PRODUCERS["MarketBuy"]),
                    event("MarketSell", -20, **PRODUCERS["MarketSell"]),
                ]
            ),
        )
        conn.commit()
        assert tracker.seed_from_database(conn, limit=2) == 3
        assert tracker.activity_snapshot().context == before
        assert not tracker.activity_snapshot().complete
    finally:
        conn.close()
