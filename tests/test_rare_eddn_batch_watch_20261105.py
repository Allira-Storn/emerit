"""Synthetic EDDN scope and same-transaction commodity-impact contracts."""

import sqlite3
from datetime import timedelta

import pytest

from emerit import rare_eddn_watch as watch
from emerit import rare_nearby, rare_ship_plan
from emerit.rare_plan_hint import NearbyHint, OriginHint
from emerit.records import MarketItem, PPObservation, SignalSighting, StationSighting
from emerit.storage import repo, schema
from tests.test_rare_ship_plan import AT, CANDIDATE, RULES, capture, fixture, selected, station
from tests.test_rare_ship_plan import NOW as PLAN_NOW

OLD = "2026-09-14T18:00:00Z"
NOW = "2026-09-14T19:00:00Z"


@pytest.fixture
def connection():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    schema.initialize(conn)
    yield conn
    conn.close()


def operations(at=NOW, *, market=71, station="Synthetic Port", item=None, watchlist=None):
    values = [item or MarketItem("rare_a", 100, 200, 3, 4)]
    return [
        (repo.upsert_market, (market, "Synthetic", station, False, at, "eddn")),
        (repo.record_market_observations, (market, at, None, "eddn", values, watchlist)),
    ]


def apply(conn, ops):
    batch = watch.prepare_batch(ops)
    assert batch.commodity_impact is not None
    assert batch.commodity_impact.claim()
    conn.execute("BEGIN IMMEDIATE")
    watch.apply_batch(conn, batch)
    conn.execute("COMMIT")
    return batch


def test_commodity_batch_is_independent_and_scoped_to_its_market():
    ops = operations()
    batch = watch.prepare_batch(ops)
    assert batch.scope == watch.Scope.receive(markets=(71,), seller_symbols=frozenset({"rare_a"}))
    assert batch.commodity_impact is not None
    ops[1][1][4][0].buy_price = 999
    assert batch.ops[1][1][4][0].buy_price == 200


@pytest.mark.parametrize("already_registered", [False, True])
def test_new_seller_at_an_unseen_market_can_change_a_rare_loop(already_registered):
    registry = watch.Registry()
    recorder = watch.DependencyRecorder()
    recorder.target_system(101)
    recorder.sellers(frozenset({"rare_a"}))
    recorder.complete()
    receipt = recorder.freeze()
    if already_registered:
        registry.register(receipt)
    unrelated = watch.prepare_batch(operations(item=MarketItem("ordinary", 100, 200, 3, 4)))
    unrelated_ticket, promoted, _ = registry.reserve(unrelated.scope)
    assert not promoted
    ticket, promoted, _ = registry.reserve(watch.prepare_batch(operations()).scope)
    assert promoted is already_registered
    if not already_registered:
        assert registry.register(receipt) == (ticket,)
    assert registry.finish(unrelated_ticket) is False
    assert registry.finish(ticket) is True


def test_unbounded_or_invalid_commodity_watch_falls_back_to_all_markets():
    recorder = watch.DependencyRecorder()
    recorder.target_system(101)
    recorder.sellers(frozenset(str(number) for number in range(watch.MAX_SELLER_SYMBOLS + 1)))
    recorder.complete()
    assert not recorder.freeze().complete
    assert watch.Scope.receive(markets=(71,), seller_symbols=frozenset({""})).unknown


def test_one_powerplay_observation_is_cloned_and_its_system_is_scoped():
    observed = PPObservation(
        101, "Synthetic", NOW, None, "eddn", "FSDJump", "Arissa Lavigny-Duval", "Fortified", ["Arissa Lavigny-Duval"]
    )
    ops = [(repo.record_pp_observation, (observed, 60))]
    batch = watch.prepare_batch(ops)
    assert batch.scope == watch.Scope.receive(systems=(101,))
    observed.powers.append("Edmund Mahon")
    assert batch.ops[0][1][0].powers == ["Arissa Lavigny-Duval"]
    multi = watch.prepare_batch(ops + [(repo.record_pp_observation, (observed, 60))])
    assert multi.scope is not None and multi.scope.unknown


def test_powerplay_scope_falls_back_for_unsupported_operations_or_identity_limits():
    observed = PPObservation(101, "Synthetic", NOW, None, "eddn", "FSDJump", "A", "Fortified", ["A"])
    pp = (repo.record_pp_observation, (observed, 60))
    unsupported = watch.prepare_batch([pp, *operations()])
    assert unsupported.scope is not None and unsupported.scope.unknown
    too_many = watch.prepare_batch([pp, *[(repo.upsert_system, (i, "X", 0.0, 0.0, 0.0, NOW)) for i in range(201, 206)]])
    assert too_many.scope is not None and too_many.scope.unknown
    station_without_system = StationSighting(
        72, None, "Synthetic", "Port", None, None, None, None, None, False, False, NOW, "eddn"
    )
    missing = watch.prepare_batch([pp, (repo.upsert_station, (station_without_system,))])
    assert missing.scope is not None and missing.scope.unknown


def test_exact_confirmation_is_noop_but_price_change_is_material(connection):
    first = apply(connection, operations(OLD))
    assert first.commodity_impact is not None and not first.commodity_impact.unchanged
    confirmed = apply(connection, operations(NOW))
    assert confirmed.commodity_impact is not None and confirmed.commodity_impact.unchanged
    changed = apply(connection, operations(NOW, item=MarketItem("rare_a", 100, 201, 3, 4)))
    assert changed.commodity_impact is not None and not changed.commodity_impact.unchanged
    row = connection.execute("SELECT buy_price, observed_at FROM market_observations WHERE is_latest=1").fetchone()
    assert (row[0], row[1]) == (201, NOW)


def test_late_insert_is_material_even_if_latest_quote_does_not_change(connection):
    apply(connection, operations(NOW))
    late = apply(connection, operations(OLD, item=MarketItem("rare_a", 100, 201, 3, 4)))
    assert late.commodity_impact is not None and not late.commodity_impact.unchanged
    row = connection.execute("SELECT buy_price, observed_at FROM market_observations WHERE is_latest=1").fetchone()
    assert (row[0], row[1]) == (200, NOW)


def test_no_watchlisted_quote_does_not_mask_new_market_or_name_change(connection):
    first = apply(connection, operations(OLD, watchlist=frozenset()))
    assert first.commodity_impact is not None and not first.commodity_impact.unchanged
    same = apply(connection, operations(NOW, watchlist=frozenset()))
    assert same.commodity_impact is not None and same.commodity_impact.unchanged
    renamed = apply(connection, operations(NOW, station="Other Port", watchlist=frozenset()))
    assert renamed.commodity_impact is not None and not renamed.commodity_impact.unchanged
    assert connection.execute("SELECT station_name FROM markets WHERE market_id=71").fetchone()[0] == "Other Port"


def test_new_station_scope_includes_target_system_before_market_is_known():
    sighting = StationSighting(
        72, 101, "Synthetic", "Synthetic Port", None, None, None, None, None, False, False, NOW, "eddn"
    )
    result = watch.prepare_batch([(repo.upsert_station, (sighting,))])
    assert result.scope == watch.Scope.receive(markets=(72,), systems=(101,))
    sighting.system_address = None
    unknown = watch.prepare_batch([(repo.upsert_station, (sighting,))])
    assert unknown.scope is not None and unknown.scope.unknown


def test_known_irrelevant_signal_bypasses_rare_fence_and_unknown_op_does_not():
    signal = SignalSighting(101, "Synthetic", "X", None, None, "other", NOW, "eddn")
    assert watch.prepare_batch([(repo.upsert_signal_sighting, (signal,))]).scope is None
    unknown = watch.prepare_batch([(lambda _conn: None, ())])
    assert unknown.scope is not None and unknown.scope.unknown


def test_oversized_or_malformed_batch_falls_back_without_dropping_operations():
    ops = operations(station="X" * (watch.MAX_BATCH_TEXT_ITEM + 1))
    batch = watch.prepare_batch(ops)
    assert batch.ops is ops and batch.commodity_impact is None
    assert batch.scope is not None and batch.scope.unknown
    malformed = watch.prepare_batch([(repo.upsert_station, ("invalid",))])
    assert malformed.scope is not None and malformed.scope.unknown


def test_failed_projection_never_suppresses_the_original_business_write(connection, monkeypatch):
    batch = watch.prepare_batch(operations())
    assert batch.commodity_impact is not None and batch.commodity_impact.claim()

    def unavailable(*_args):
        raise MemoryError("synthetic projection failure")

    monkeypatch.setattr(watch, "_market_projection", unavailable)
    connection.execute("BEGIN IMMEDIATE")
    watch.apply_batch(connection, batch)
    connection.execute("COMMIT")
    assert not batch.commodity_impact.unchanged
    assert connection.execute("SELECT buy_price FROM market_observations WHERE is_latest=1").fetchone()[0] == 200


def test_new_nearby_station_changes_a_new_search_not_an_existing_frozen_hint(connection):
    fixture(connection)
    capture(connection, market=22, name="Later Origin", commodity="laterrare", at=AT)
    for index in range(257):
        moment = (PLAN_NOW - timedelta(minutes=10) + timedelta(seconds=index)).isoformat()
        capture(connection, market=11, name="Origin", at=moment)
    connection.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=11")
    hint = NearbyHint(
        ("synthetic", 1, 2, 3),
        1,
        "Target",
        150.0,
        PLAN_NOW.isoformat(),
        (OriginHint(11, "syntheticrare", 2),),
        (),
        1,
        1,
        1,
    )

    def plan():
        return rare_ship_plan.load(
            connection,
            RULES,
            now=PLAN_NOW,
            system_address=1,
            selected=selected(),
            candidate=CANDIDATE,
            nearby_hint=hint,
        )

    before = plan()
    repo.upsert_system(connection, 3, "Later Origin", 130.0, 0.0, 0.0, AT)
    station(connection, 22, 3, "Later Origin")
    connection.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=22")
    after = plan()
    assert after["proposals"] == before["proposals"]
    assert after["nearby_extension"] == before["nearby_extension"]
    fresh = rare_nearby.read(connection, rare_nearby.Request("Target", 150.0), now=PLAN_NOW)
    assert any(item.market_id == 22 for item in (*fresh.offers, *fresh.leads))
