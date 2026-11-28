# SPDX-License-Identifier: GPL-3.0-or-later
"""Role acquisition estimates use native synthetic loops, not derived-table fixtures."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from emerit import candidates, loops, ship_role_reader, ship_roles
from emerit.powerplay import iso_utc
from emerit.records import SignalSighting
from emerit.storage import repo
from tests.test_acquisition_mining_source import NOW, RULES, SUPPORT, TARGET, setup_world
from tests.test_acquisition_mining_source import frozen_clocks as frozen_clocks
from tests.test_candidates import _ring
from tests.test_mining_loops import afternoon_events, write_journal
from tests.test_power_loops import EVERYTHING, _prepare
from tests.test_power_loops import TARGET as TRANSPORT_TARGET
from tests.test_ship_role_candidates import custom, stored


def test_explicit_mining_role_cannot_reuse_the_old_fitted_ships_measured_acquisition_route(settings, monkeypatch):
    monkeypatch.setattr(candidates, "_basket", lambda *_args, **_kwargs: None)
    conn = setup_world(settings)
    try:
        inherited = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
        assert inherited.merits_per_hour_est is not None
        stored(conn, laser_mining=custom("laser_mining", 40, "L", methods=("laser",)))
        selected = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
        assert selected.evidence["acquisition_source"]["address"] == SUPPORT
        assert selected.evidence["acquisition_source"]["distance_ly"] == 17
        assert selected.evidence["mining_role"]["mode"] == "custom"
        assert selected.merit_score["capacity"] == 40
        assert selected.merits_per_hour_est is None
        assert all(
            row.get("merits_per_hour") is None for row in selected.evidence["acquisition_source"].get("others", [])
        )
    finally:
        conn.close()


def test_declared_selected_capacity_changes_acquisition_time_without_changing_the_physical_ship(settings, monkeypatch):
    monkeypatch.setattr(candidates, "_basket", lambda *_args, **_kwargs: None)
    # Native Powerplay loops provide generic stop/jump medians; the selected
    # hypothetical outfit still cannot use their different ship's jump range.
    _prepare(settings).close()
    # Three complete native mining sessions make the independent family estimate
    # admissible. One local session alone is correctly insufficient for a new outfit.
    for days in (3, 2, 1):
        events = afternoon_events()
        for event in events:
            event["timestamp"] = iso_utc(datetime.fromisoformat(event["timestamp"]) - timedelta(days=days))
        stamp = datetime.fromisoformat(events[0]["timestamp"]).strftime("%Y-%m-%dT%H%M%S")
        write_journal(settings.journal_dir, f"Journal.{stamp}.01.log", events)
    conn = setup_world(settings)
    try:
        capacities, shares = [], []
        measures = loops.measure(conn, RULES)
        assert measures.jump_seconds is not None and measures.stop_seconds is not None
        for capacity in (40, 160):
            stored(
                conn,
                laser_mining=custom(
                    "laser_mining", capacity, "L", methods=("laser",), loaded=20, empty=35, reference=160
                ),
            )
            selected = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
            capacities.append(selected.merit_score["capacity"])
            assert selected.merits_per_hour_est is not None and selected.score_confidence == "C"
            assert selected.evidence["acquisition_source"]["address"] == SUPPORT
            note = next(note for note in selected.merit_score["notes"] if note.startswith("boucle d'acquisition"))
            assert f"{capacity} t" in note and "route réelle inconnue" in note
            shares.append(selected.merit_score["loop_share"])
        assert capacities == [40, 160]
        assert 0 < shares[0] < shares[1] < 1
    finally:
        conn.close()


def test_real_transport_and_flood_receive_distinct_holds_and_only_the_changed_assignment_moves(settings):
    settings = replace(settings, market_max_age_hours=720)
    conn = _prepare(settings)
    try:
        results = []
        for transport_capacity in (100, 200):
            document = stored(
                conn,
                bulk_cargo=custom("bulk_cargo", transport_capacity, "L", loaded=20, empty=35, reference=200),
                medium_cargo=custom("medium_cargo", 20, "M", loaded=20, empty=35, reference=20),
            )
            document = replace(
                document,
                assignments=tuple(
                    (key, "medium_cargo" if key == "flood" else value) for key, value in document.assignments
                ),
            )
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(document))
            conn.execute("COMMIT")
            selected = candidates.evaluate_one(
                conn, TRANSPORT_TARGET, "Example Reach", settings, RULES, now=NOW, activities=EVERYTHING
            )
            rows = {row["key"]: row for row in selected.activity_scores}
            transport, flood = rows[loops.TRANSPORT], rows[loops.FLOOD]
            assert transport["merits_per_hour"] is not None and flood["merits_per_hour"] is not None
            assert transport["role_context"]["fields"]["capacity"]["value"] == transport_capacity
            assert flood["role_context"]["fields"]["capacity"]["value"] == 20
            assert loops.COMBINED not in rows
            results.append((transport["merits_per_hour"], flood["merits_per_hour"]))
        assert results[0][0] < results[1][0]
        assert results[0][1] == results[1][1]
    finally:
        conn.close()


@pytest.mark.parametrize(
    "mode,change",
    [
        ("MainGame", None),
        ("Operation", None),
        ("MainGame", "refit"),
        ("MainGame", "transit"),
        ("MainGame", "sale"),
    ],
)
def test_fleet_acquisition_requires_the_observed_buyer_outfit_and_load(settings, monkeypatch, mode, change):
    from tests import test_mining_loops as journal

    events = afternoon_events()
    events.insert(1, {**events[0], "event": "GameModeChange", "GameMode": mode})
    # This native run sold all 214 mined tonnes at Amber, after exactly one docking.
    events = [e for e in events if e["timestamp"] < "2026-10-03T12:33:00Z"]
    events.extend(
        [
            journal._ev(
                "12:33:19",
                "MarketSell",
                MarketID=journal.AMBER,
                Type="bromellite",
                Count=194,
                SellPrice=48_000,
                TotalSale=194 * 48_000,
                AvgPricePaid=0,
            ),
            journal._ev("12:33:20", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=7702, TotalMerits=14000),
            journal._ev(
                "12:33:25",
                "MarketSell",
                MarketID=journal.AMBER,
                Type="tritium",
                Count=20,
                SellPrice=56_000,
                TotalSale=20 * 56_000,
                AvgPricePaid=0,
            ),
            journal._ev("12:33:26", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=926, TotalMerits=14926),
            journal._ev("12:34:43", "Undocked", StationName="Amber", MarketID=journal.AMBER),
            journal._ev("12:34:55", "Shutdown"),
        ]
    )
    if change in ("transit", "sale"):
        # Keep the sale within the fixture clock, inserting a 90-minute pause
        # between the jump and docking, or between docking and the first sale.
        boundary = "12:32:59" if change == "transit" else "12:33:19"
        for event in events:
            if event["timestamp"] < f"2026-10-03T{boundary}Z":
                event["timestamp"] = iso_utc(datetime.fromisoformat(event["timestamp"]) - timedelta(minutes=90))
    if change == "refit":
        events.append(journal._ev("12:30:00", "ShipyardSwap", ShipID=77, ShipType="anaconda"))
        events.sort(key=lambda e: e["timestamp"])
    monkeypatch.setattr(journal, "afternoon_events", lambda: events)
    conn = setup_world(settings)
    try:
        snapshot = ship_role_reader.load(conn, settings, RULES, NOW)
        measures = loops.measure(conn, RULES)
        if mode != "MainGame" or change:
            assert not measures.mining.acquisition_routes
            if change in ("transit", "sale"):
                (trip,) = measures.mining.complete()
                assert change in trip.truncated_phases and trip.phases["other"] > 0
                selected = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
                assert selected.merits_per_hour_est is None
            return
        (outfit,) = snapshot.fleet_mining
        (sample,) = measures.mining.acquisition_routes[(SUPPORT, TARGET, journal.AMBER)]
        assert sample.loadout == (outfit.role.reference.event_id, outfit.role.reference.timestamp)
        assert sample.sold_tons == 214 and not sample.measured_return
        origin = loops.Place(SUPPORT, "Appui", (17.0, 0.0, 0.0))
        target = loops.Place(TARGET, "Cible", (0.0, 0.0, 0.0))
        params = dict(
            markets=((journal.AMBER, "Amber"),), site="Appui 3 A Ring", rearm=True, station="Amber", capacity=214
        )

        def route(context=outfit, timings=measures, **changes):
            return loops.fleet_mining_trip(origin, target, timings, context, **{**params, **changes})

        direct = route()
        assert direct and direct.seconds == sample.seconds and direct.grade == "B" and "montage observé" in direct.text
        assert route(capacity=160).grade == "C"
        foreign_role = replace(
            outfit.role, ship_key=(outfit.role.ship_key[0], "different-owner", *outfit.role.ship_key[2:])
        )
        assert route(replace(outfit, role=foreign_role)) is None
        proposed = replace(outfit, fleet_ship=replace(outfit.fleet_ship, equipment="proposed"))
        borrowed = route(proposed)
        assert borrowed.grade == "C" and "montage comparable" in borrowed.text and "Type-11" in borrowed.text
        assert route(markets=((journal.LINDEN, "Linden"),)) is None
        assert route(site="Appui 4 A Ring") is None
        wrong_tools = replace(
            outfit,
            role=replace(
                outfit.role,
                fields=tuple(
                    (key, replace(value, value="laser_medium") if key == "tools" else value)
                    for key, value in outfit.role.fields
                ),
            ),
        )
        assert route(wrong_tools) is None
        no_range = replace(
            outfit,
            role=replace(
                outfit.role, fields=(*outfit.role.fields, ("loaded_range", ship_roles.EvidenceValue(None, "user")))
            ),
        )
        assert route(no_range) is None
        # A received RES puts this acquisition target in the ranking universe as well as the system sheet.
        repo.upsert_signal_sighting(
            conn, SignalSighting(TARGET, None, "Cible", None, None, "res_low", iso_utc(NOW), "journal")
        )
        selected = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
        option = next(item for item in selected.evidence["mining_ship_options"] if item.get("merits_per_hour"))
        assert option["station"] == "Amber" and option["sell_price"] == selected.best_sell_price
        assert option["loop_share"] == selected.merit_score["loop_share"] and 0 < option["loop_share"] < 1
        # The measured journey starts at the first ring. The second ring's denser survey must not hide it.
        _ring(conn, SUPPORT, "Appui", 4, "Appui 4", [("Appui 4 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(
            conn, SUPPORT, "Appui", 4, "Appui 4 A Ring", {"bromellite": 5}, iso_utc(NOW), "journal", complete=True
        )
        args = {"now": NOW, "methods": frozenset({"laser"}), "commodities": frozenset({"bromellite"})}
        sheet_result = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, **args)
        ranked = next(c for c in candidates.generate(conn, settings, RULES, **args) if c.system_address == TARGET)
        for result in (sheet_result, ranked):
            assert result.evidence["mining_quote"]["site"] == "Appui 3 A Ring"
            assert result.evidence["mining_quote"]["laser_hotspot_status"] == "confirmed"
            assert result.best_station == "Amber" and result.merit_score["merits_per_hour"] > 0
        assert sheet_result.merit_score["merits_per_hour"] == ranked.merit_score["merits_per_hour"]
        expected = (
            selected.best_station,
            selected.best_sell_price,
            selected.merit_score["tons_per_hour"]["value"],
            selected.merit_score["loop_share"],
            selected.merits_per_hour_est,
        )
        for mode in ("follow_latest", "pinned"):
            config = ship_roles.RoleConfig(
                "laser_mining", mode, outfit.role.ship_key, outfit.role.reference if mode == "pinned" else None
            )
            base = ship_roles.convert_legacy()
            doc = replace(base, roles=tuple(config if entry.role == config.role else entry for entry in base.roles))
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(doc))
            conn.execute("COMMIT")
            sheet = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
            ranking = next(c for c in candidates.generate(conn, settings, RULES, now=NOW) if c.system_address == TARGET)
            for result in (sheet, ranking):
                assert (
                    result.best_station,
                    result.best_sell_price,
                    result.merit_score["tons_per_hour"]["value"],
                    result.merit_score["loop_share"],
                    result.merits_per_hour_est,
                ) == expected
        # A completed survey withdrawing the target hotspot rules out that ring even with a measured trip.
        later = NOW + timedelta(seconds=1)
        repo.upsert_ring_signals(
            conn, SUPPORT, "Appui", 3, "Appui 3 A Ring", {}, iso_utc(later), "journal", complete=True
        )
        withdrawn = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, **{**args, "now": later})
        assert withdrawn.evidence["mining_quote"]["site"] == "Appui 4 A Ring"
        assert withdrawn.merit_score["merits_per_hour"] is None
    finally:
        conn.close()


def test_automatic_acquisition_uses_capped_measured_ranges_and_all_chosen_market_stops(settings, conn):
    from tests.test_fleet_mining_options import MOMENT, three_ships

    three_ships(conn)
    snapshot = ship_role_reader.load(conn, settings, RULES, MOMENT)
    context = next(ctx for ctx in snapshot.fleet_mining if ctx.role.field("model").value == "anacondamkii")
    # The proposed outfit has a native maximum of 38.5 ly; even the shortest measured donor jumps 70.
    measures = loops.LoopMeasures(jump_seconds=(45, 4), stop_seconds=(300, 4), jump_ranges={"mandalay": 70})
    origin = loops.Place(SUPPORT, "Appui", (0.0, 0.0, 0.0))
    target = loops.Place(TARGET, "Cible", (60.0, 0.0, 0.0))
    selection = candidates._route_markets(
        [
            {"market_id": 1, "station": "First"},
            {"market_id": 1, "station": "First"},
            {"market_id": 2, "station": "Second"},
        ]
    )
    route = loops.fleet_mining_trip(
        origin, target, measures, context, markets=selection, site=None, rearm=False, station="Second", capacity=390
    )
    assert route and route.grade == "C" and route.seconds == 4 * 45 + 4 * 300
    assert all(word in route.text for word in ("Mandalay", "plafonnée", "First", "Second"))
    assert "détour aux drones" in route.text
    absent = loops.fleet_mining_trip(
        origin,
        target,
        replace(measures, jump_ranges={}),
        context,
        markets=selection,
        site=None,
        rearm=False,
        station="Second",
        capacity=390,
    )
    assert absent is None
