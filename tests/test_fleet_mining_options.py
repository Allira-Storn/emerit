# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Every mining option owns its physical fit, evidence and throughput."""

from dataclasses import replace
from datetime import timedelta

import pytest

from emerit import fleet, score, ship_role_reader, ship_roles
from emerit.rules import load_rules
from emerit.storage import repo
from emerit.trials import TrialSummary
from tests.test_fleet import NOW, add, base, outfit

MOMENT = NOW + timedelta(hours=1)


def fitted(identity, model, tons, *items):
    return (
        "Loadout",
        {
            **outfit(identity, capacity=tons),
            "Ship": model,
            "Modules": [{"Slot": f"Hardpoint{index}", "Item": item} for index, item in enumerate(items)],
        },
    )


def three_ships(conn):
    add(
        conn,
        base()
        + [
            fitted(1, "LakonMiner", 240, "hpt_miningtoolv2_fixed_large"),
            fitted(2, "AnacondaMkII", 390),
            fitted(3, "PantherMkII", 1120),
        ],
    )


def test_observed_and_proposed_fits_keep_own_capacity_and_pad(conn, settings):
    three_ships(conn)
    rules = load_rules()
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, "1254")
    conn.execute("COMMIT")
    snapshot = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert snapshot.document.status == "absent"
    assert set(snapshot.fleet_assignments) == {"ring_mining", "planetary_mining", "power_transport", "flood"}
    assert {
        c.role.ship_key[2]: (
            ship_role_reader.effective_capacity(c),
            ship_role_reader.effective_pad(c),
            c.fleet_ship.tool_counts,
            c.fleet_ship.equipment,
        )
        for c in snapshot.fleet_mining
    } == {
        1: (240, "M", (("miningtoolv2_large", 1),), "observed"),
        2: (390, "L", (("miningtoolv2_large", 1),), "proposed"),
        3: (1120, "L", (("laser_medium", 2),), "proposed"),
    }
    panther = next(c for c in snapshot.fleet_mining if c.role.ship_key[2] == 3)
    assert snapshot.for_context(panther).context("ring_mining") is panther
    add(conn, [fitted(3, "PantherMkII", 830, *["hpt_mininglaser_fixed_medium"] * 4)], start=20, line_start=20)
    updated = ship_role_reader.load(conn, settings, rules, MOMENT)
    current = next(c for c in updated.fleet_mining if c.role.ship_key[2] == 3)
    assert (current.fleet_ship.equipment, current.fleet_ship.tool_counts) == ("observed", (("laser_medium", 4),))
    assert updated.fingerprint != snapshot.fingerprint and panther.fingerprint != current.fingerprint
    add(conn, [fitted(3, "PantherMkII", 830, "hpt_mininglaser_fixed_medium")], start=30, line_start=30)
    options = ship_role_reader.load(conn, settings, rules, MOMENT).fleet_mining
    assert {(ctx.fleet_ship.equipment, ctx.fleet_ship.tool_counts) for ctx in options if ctx.role.ship_key[2] == 3} == {
        ("observed", (("laser_medium", 1),)),
        ("proposed", (("laser_medium", 2),)),
    }
    assert len({ctx.fingerprint for ctx in options if ctx.role.ship_key[2] == 3}) == 2


def test_only_carriers_own_outfit_or_launch_establishes_vehicle(conn, settings):
    settings = replace(settings, mining_methods=frozenset({"laser", "planetary"}))
    add(
        conn,
        base()
        + [
            fitted(1, "LakonMiner", 240, "int_largebuggybay_size4_class3"),
            ("LaunchSRV", {"SRVType": "mev_rhino"}),
            fitted(2, "PantherMkII", 500),
            fitted(3, "AnacondaMkII", 390, "int_mkiilargebuggybay_size4_class3"),
        ],
    )
    snapshot = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    facts = {c.role.ship_key[2]: c for c in snapshot.fleet_planetary}
    assert set(facts) == {1, 3}
    assert (facts[1].fleet_ship.equipment, facts[1].fleet_ship.source) == ("observed", "LaunchSRV")
    assert facts[3].fleet_ship.equipment == "proposed" and facts[3].role.field("vehicle").source == "compatible_hangar"
    filtered = ship_role_reader.load(conn, settings, load_rules(), MOMENT, methods=frozenset({"laser"}))
    assert filtered.fleet_planetary == () and "planetary_mining" in filtered.fleet_assignments


def test_manual_selection_can_only_use_its_admitted_equipment(conn, settings):
    three_ships(conn)
    rules = load_rules()
    auto = ship_role_reader.load(conn, settings, rules, MOMENT)
    chosen = next(c for c in auto.fleet_mining if c.role.ship_key[2] == 2)
    doc = ship_roles.convert_legacy()
    doc = replace(
        doc,
        roles=tuple(
            ship_roles.RoleConfig(role.role, "follow_latest", chosen.role.ship_key)
            if role.role == "laser_mining"
            else role
            for role in doc.roles
        ),
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(doc))
    conn.execute("COMMIT")
    manual = ship_role_reader.load(conn, settings, rules, MOMENT)
    assert manual.fleet_mining == () and "ring_mining" not in manual.fleet_assignments
    assert manual.context("ring_mining").role.ship_key == chosen.role.ship_key
    assert ship_role_reader.effective_methods(manual.context("ring_mining"), rules) == frozenset()


def test_editor_and_ranking_use_one_complete_inventory_even_when_another_hull_is_selected(conn, settings):
    rules = load_rules()
    add(
        conn,
        base(12) + [("Loadout", outfit(12, name="Surveyor")), fitted(23, "LakonMiner", 240), ("Loadout", outfit(12))],
    )
    expected = fleet.load(conn, rules, MOMENT)
    short = fleet.load(conn, rules, MOMENT, reference_history=False)
    assert short["selected"]["ship"]["name"] is None and expected["selected"]["ship"]["name"] == "Surveyor"
    key = next(ship["key"] for ship in expected["ships"] if ship["ship_id"] == 23)
    document = ship_roles.convert_legacy()
    configured = replace(
        document,
        roles=tuple(
            replace(config, mode="follow_latest", ship_key=key) if config.role == "planetary_mining" else config
            for config in document.roles
        ),
    )
    for stored in (None, configured):
        if stored:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(stored))
            conn.execute("COMMIT")
        statements = []
        conn.set_trace_callback(statements.append)
        snapshot, native = ship_role_reader.load_with_fleet(conn, settings, rules, MOMENT)
        conn.set_trace_callback(None)
        assert native["selected"]["selection_key"] == expected["current_key"]
        assert native["mining_ships"] == expected["mining_ships"]
        assert sum("SELECT value FROM meta WHERE key='fleet:dataset_id'" in s for s in statements) == 1
        assert snapshot.fingerprint == ship_role_reader.load(conn, settings, rules, MOMENT).fingerprint
        assert next(c for c in snapshot.fleet_mining if c.role.ship_key[2] == 12).fleet_ship.name == "Surveyor"


def test_explicit_and_compared_native_type11_share_ring_and_planetary_facts(conn, settings):
    rules = load_rules()
    settings = replace(settings, mining_methods=frozenset({"laser", "planetary"}))
    add(conn, base() + [fitted(1, "LakonMiner", 240, "hpt_miningtoolv2_fixed_large", "int_largebuggybay_size4_class3")])
    compared = ship_role_reader.load(conn, settings, rules, MOMENT)
    key = compared.fleet_mining[0].role.ship_key
    document = ship_roles.convert_legacy(mining_capacity=1254, pad="L", methods=("laser", "planetary"))
    chosen = replace(
        document,
        roles=tuple(
            replace(config, mode="follow_latest", ship_key=key)
            if config.role in ("laser_mining", "planetary_mining")
            else config
            for config in document.roles
        ),
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(chosen))
    conn.execute("COMMIT")
    selected = ship_role_reader.load(conn, settings, rules, MOMENT)
    for expected in (*compared.fleet_mining, *compared.fleet_planetary):
        actual = selected.context(expected.assignment)
        assert ship_role_reader.effective_capacity(actual) == ship_role_reader.effective_capacity(expected) == 240
        assert ship_role_reader.effective_pad(actual) == ship_role_reader.effective_pad(expected) == "M"
        assert ship_role_reader.effective_methods(actual, rules) == ship_role_reader.effective_methods(expected, rules)
        assert actual.role.field("vehicle") == expected.role.field("vehicle")


def test_calibration_shares_one_history_without_multiplying_by_mounts(conn, settings):
    three_ships(conn)
    rules = load_rules()
    options = ship_role_reader.load(conn, settings, rules, MOMENT).fleet_mining
    history = (
        score.MiningSample("asteroid", 450, "lakonminer", "miningtoolv2_large", "hotspot", "platinum", "metallic"),
    ) * 3
    history += (score.MiningSample("asteroid", 200, "python", "laser_medium", "hotspot", "platinum", "metallic"),) * 3
    history += (score.MiningSample("planetary", 100),) * 9
    base_measure = replace(score.calibrate(conn, rules), mining_history=history)
    reads = []
    conn.set_trace_callback(reads.append)
    measured = score.fleet_calibrations(conn, rules, options, base=base_measure)
    conn.set_trace_callback(None)
    assert not reads
    assert all(
        item.loops.mining.extraction_history is base_measure.loops.mining.extraction_history
        for item in measured.values()
    )
    compared = next(measured[c.fingerprint] for c in options if c.role.ship_key[2] == 2)
    assert compared.mining_rate_models == ("lakonminer",)
    assert {
        c.role.ship_key[2]: (
            measured[c.fingerprint].tons_per_hour["asteroid"],
            measured[c.fingerprint].tools_samples,
            measured[c.fingerprint].mining_rate_basis,
        )
        for c in options
    } == {1: (450, 3, "model_tools"), 2: (450, 3, "same_tools"), 3: (200, 3, "same_tools")}


@pytest.mark.parametrize(
    ("reserve", "hold", "reasons"),
    [
        ((), 240, ()),
        ((None,), None, ()),
        ((0,), 240, ()),
        ((200,), 40, ()),
        ((241,), None, ("reserves_exceed_capacity",)),
    ],
)
def test_automatic_hull_preserves_each_reserve_declaration(conn, settings, reserve, hold, reasons):
    three_ships(conn)
    original = ship_roles.convert_legacy()
    config = replace(
        original,
        roles=tuple(
            replace(role, overrides=tuple(("reserves", ship_roles.EvidenceValue(value, "user")) for value in reserve))
            if role.role == "laser_mining"
            else role
            for role in original.roles
        ),
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, ship_roles.dump_roles(config))
    conn.execute("COMMIT")
    snapshot = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    context = next(ctx for ctx in snapshot.fleet_mining if ctx.role.ship_key[2] == 1)
    assert ship_role_reader.effective_capacity(context) == hold and context.role.reasons == reasons


@pytest.mark.parametrize(
    ("value", "origin", "status"), [(None, "user", "valid"), ([], "user", "valid"), (None, "unknown", "invalid")]
)
def test_persisted_absence_of_mining_methods_cannot_restore_native_fleet_defaults(
    conn, settings, value, origin, status
):
    import json

    three_ships(conn)
    raw = json.loads(ship_roles.dump_roles(ship_roles.convert_legacy()))
    for role in ("laser_mining", "planetary_mining"):
        raw["roles"][role]["overrides"]["methods"] = {
            "value": value,
            "origin": origin,
            "at": None,
            "source": None,
            "reference": None,
            "unit": None,
        }
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, ship_role_reader.META_KEY, json.dumps(raw))
    conn.execute("COMMIT")
    snapshot = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    assert snapshot.document.status == status
    assert not snapshot.fleet_mining and not snapshot.fleet_planetary
    if status == "valid":
        assert set(snapshot.fleet_assignments) == {"ring_mining", "planetary_mining", "power_transport", "flood"}
    else:
        assert snapshot.document.reasons == ("invalid_origin",)


def test_one_comparable_laser_session_precedes_unrelated_platinum_hotspot_outfits(conn, settings):
    three_ships(conn)
    rules = load_rules()
    options = ship_role_reader.load(conn, settings, rules, MOMENT).fleet_mining
    panther = next(c for c in options if c.role.ship_key[2] == 3)
    history = (
        score.MiningSample("asteroid", 700, "lakonminer", "miningtoolv2_large", "hotspot", "platinum", "metallic"),
    ) * 12
    history += (score.MiningSample("asteroid", 60, "explorer_nx", "laser_medium", "plain", "osmium", "metallic"),)
    shared = replace(score.calibrate(conn, rules), mining_history=history)
    cal = score.fleet_calibrations(conn, rules, (panther,), base=shared)[panther.fingerprint]
    result = score.score_candidate(
        250000,
        "laser",
        TrialSummary(),
        cal,
        rules,
        hotspot=True,
        commodity="platinum",
        ring_class="metallic",
        role_context=panther,
    )
    assert (cal.mining_rate_basis, cal.mining_rate_models, cal.tools_samples) == (
        "sparse_same_tools",
        ("explorer_nx",),
        1,
    )
    assert result.tons_per_hour.value == 60
    assert result.confidence == "C" and result.merits_per_hour > 0


def test_physical_local_cycle_uses_own_hold_and_work_rate_with_attributed_travel(conn, settings):
    three_ships(conn)
    rules = load_rules()
    options = ship_role_reader.load(conn, settings, rules, MOMENT).fleet_mining
    local = (
        score.LocalTripSample("lakonminer", "miningtoolv2_large", 600, True),
        score.LocalTripSample("lakonminer", "miningtoolv2_large", 800, False),
        score.LocalTripSample("python", "laser_small+subsurface_small", 300, True),
    )
    work = (
        score.MiningSample("asteroid", 500, "lakonminer", "miningtoolv2_large", "hotspot", "platinum", "metallic"),
        score.MiningSample("asteroid", 100, "python", "laser_medium", "hotspot", "platinum", "metallic"),
    ) * 3
    base = replace(
        score.calibrate(conn, rules), local_trip_history=local, mining_history=work, loop_share=0.816, loop_samples=94
    )
    cal = score.fleet_calibrations(conn, rules, options, base=base)
    for ctx, expected in zip(
        sorted(options, key=lambda c: c.role.ship_key[2]),
        ((240, 500, 700, "model_tools", 1), (390, 500, 700, "same_tools", 1), (1120, 100, 300, "tool_family", 1)),
        strict=True,
    ):
        hold, rate, trip, basis, returns = expected
        measured = cal[ctx.fingerprint]
        assert (measured.local_trip.basis, measured.local_trip.measured_returns) == (basis, returns)
        sale = dict(hotspot=True, commodity="platinum", ring_class="metallic", role_context=ctx)
        result = score.score_candidate(275000, "laser", TrialSummary(), measured, rules, **sale)
        compared = score.score_candidate(275000, "laser", TrialSummary(), measured, rules, describe_cycle=False, **sale)
        assert (compared.merits_per_hour, compared.confidence, compared.loop_share) == (
            result.merits_per_hour,
            result.confidence,
            result.loop_share,
        )
        assert all("Modèles de référence" not in note for note in compared.notes)
        fill = hold / rate * 3600
        assert result.loop_share == pytest.approx(fill / (fill + trip))
        assert any("Modèles de référence" in note for note in result.notes)
        routed = score.score_candidate(
            275000,
            "laser",
            TrialSummary(),
            measured,
            rules,
            loop=score.Factor(0.4, "route", "Acquisition"),
            role_context=ctx,
        )
        assert routed.loop_share == 0.4 and all("Modèles de référence" not in n for n in routed.notes)
        no_trip = replace(measured, local_trip=None)
        missing = score.score_candidate(275000, "laser", TrialSummary(), no_trip, rules, role_context=ctx)
        assert missing.confidence == "C" and missing.loop_share is None


def test_mining_travel_excludes_interstellar_and_vehicle_trips_and_replaces_only_absent_returns():
    from types import SimpleNamespace

    from emerit.mining_loops import MiningLoopMeasures

    def trip(**changes):
        sale = SimpleNamespace(role="sale", rearm=True, system=1)
        attrs = dict(
            source=1,
            target=1,
            origin=1,
            vehicle=False,
            broken=False,
            sessions=(7,),
            ship="python",
            sale_stops=(sale,),
            stops=(sale,),
            direct_ring_sale=True,
            truncated_phases=frozenset(),
            phases={"transit": 120, "return": 100, "sale": 30, "search": 125, "restock": 10},
        )
        return SimpleNamespace(**(attrs | changes))

    history = score._local_trips(
        MiningLoopMeasures(
            loops=(
                trip(),
                trip(origin=2),
                trip(truncated_phases={"return"}),
                trip(target=2),
                trip(vehicle=True),
                trip(broken=True),
                trip(direct_ring_sale=False),
                trip(truncated_phases={"transit"}),
                trip(truncated_phases={"sale"}),
            )
        ),
        {7: ("python", "laser_medium")},
    )
    assert history == (
        score.LocalTripSample("python", "laser_medium", 250, True),
        score.LocalTripSample("python", "laser_medium", 270, False),
        score.LocalTripSample("python", "laser_medium", 270, False),
    )
    fallback = score._local_trip(history, "unflown", "abrasion_small")
    assert fallback == score.LocalTrip(270, 3, ("python",), "local_fleet", 1)


def test_direct_buyer_requires_all_actual_mining_sessions_in_one_system_and_no_other_docking():
    from emerit.mining_loops import _direct_ring_sale

    ring = {"system_address": 1, "vehicle": None}
    assert _direct_ring_sale([ring, ring], 1, [2], 2)
    assert not _direct_ring_sale([ring, ring | {"system_address": 2}], 1, [2], 2)
    assert not _direct_ring_sale([ring, ring | {"vehicle": "mev_rhino"}], 1, [2], 2)
    assert not _direct_ring_sale([ring], 1, [1, 2], 2)
