# SPDX-License-Identifier: GPL-3.0-or-later
"""Refused role proof never becomes a transport, flooding or combined rate."""

from dataclasses import replace

import pytest

from emerit import loops, score, ship_role_reader, ship_roles
from tests.test_candidates import NOW
from tests.test_ship_role_candidates import RULES, context, custom, loop_context, stored

MEASURES = loops.LoopMeasures(jump_seconds=(60.0, 3), stop_seconds=(120.0, 3), rank=100)
TARGET = loops.Target(loops.Place(2, "Synthetic Target", (100, 0, 0)), "undermining", "Li Yong-Rui")


@pytest.mark.parametrize("mode", ["follow_latest", "pinned"])
def test_unavailable_native_identity_keeps_complete_overrides_but_refuses_every_loop(conn, settings, monkeypatch, mode):
    config = replace(
        custom("bulk_cargo", 100, "M", loaded=20, empty=40, reference=100),
        mode=mode,
        ship_key=("synthetic_dataset", "synthetic_scope", 77, "synthetic_continuity"),
        loadout_reference=(
            ship_roles.LoadoutReference(10, "Journal.synthetic.log", 4, "2026-09-14T18:00:00Z", "a" * 64)
            if mode == "pinned"
            else None
        ),
    )
    stored(conn, bulk_cargo=config)
    received = ship_role_reader.load(conn, settings, RULES, NOW).context("power_transport")
    assert received.role.reasons == ("configuration_unavailable",)
    assert dict(received.role.fields)["capacity"] == dict(config.overrides)["capacity"]
    before = received.role
    selected = loop_context(conn, received)
    calibration = score.Calibration(loops=MEASURES)
    line, carried = loops._transport_line(TARGET, selected, RULES, calibration, "Transport")
    assert line.merits_per_hour is None and carried is None
    assert "Configuration de vaisseau indisponible" in line.detail
    assert loops._flood_line(TARGET, (), selected, RULES, calibration, "Flood").merits_per_hour is None
    assert selected.route(selected.own[0], 100, TARGET, MEASURES) is None
    assert loops._declared_route(selected.own[0], 100, TARGET, MEASURES, received, 100) is None

    def unwanted_market_read(*args):
        raise AssertionError("Refused configuration must precede quote or route selection")

    monkeypatch.setattr(selected, "quotes", unwanted_market_read)
    lines = loops.loop_lines(TARGET, selected, RULES, calibration)
    assert {line.key for line in lines} == {loops.TRANSPORT, loops.FLOOD}
    assert all(line.merits_per_hour is None and line.confidence is None for line in lines)
    assert received.role == before  # refusal never removes the user's declarations.


@pytest.mark.parametrize(
    "role,measures,reason,words",
    [
        (
            context("bulk_cargo", None, loaded=20, empty=40, reference=100),
            MEASURES,
            "useful_capacity_unknown",
            "Soute utile inconnue",
        ),
        (
            context("bulk_cargo", 100, reserves=None, loaded=20, empty=40, reference=100),
            MEASURES,
            "useful_capacity_unknown",
            "réserves",
        ),
        (
            context("bulk_cargo", 0, loaded=20, empty=40, reference=100),
            MEASURES,
            "useful_capacity_zero",
            "Soute utile nulle",
        ),
        (
            context("bulk_cargo", 100, pad=None, loaded=20, empty=40, reference=100),
            MEASURES,
            "pad_unknown",
            "Accès aux stations inconnu",
        ),
        (context("bulk_cargo", 100), MEASURES, "range_unknown", "portées et sa charge de référence"),
        (
            context("bulk_cargo", 100, loaded=20, empty=40, reference=100),
            loops.LoopMeasures(rank=100),
            "travel_time_unknown",
            "temps par saut et par escale",
        ),
        (context("bulk_cargo", 100, loaded=20, empty=40), MEASURES, "range_unknown", "charge de référence"),
        (
            context("bulk_cargo", 100, reserves=101, loaded=20, empty=40, reference=100),
            MEASURES,
            "useful_capacity_unknown",
            "réserves",
        ),
    ],
    ids=[
        "capacity_unknown",
        "reserves_unknown",
        "capacity_zero",
        "pad_unknown",
        "range_unknown",
        "time_unknown",
        "reference_unknown",
        "incompatible_reserves",
    ],
)
def test_explicit_role_refusal_precedes_false_missing_market_or_trip_explanations(conn, role, measures, reason, words):
    selected = loop_context(conn, role)
    calibration = score.Calibration(loops=measures)
    assert loops._role_problem(role, measures) == reason
    line, carried = loops._transport_line(TARGET, selected, RULES, calibration, "Transport")
    flood = loops._flood_line(TARGET, (), selected, RULES, calibration, "Flood")
    assert carried is None and line.merits_per_hour is None and flood.merits_per_hour is None
    assert words in line.detail and words in flood.detail
    # An unknown role pad has already made the target's station unavailable.
    # Its role explanation still exists instead of silently losing both lines.
    lines = loops.loop_lines(replace(TARGET, station=False), selected, RULES, calibration)
    assert {line.key for line in lines} == {loops.TRANSPORT, loops.FLOOD}
    assert all(words in line.detail and line.merits_per_hour is None for line in lines)
    assert loops._declared_route(selected.own[0], 100, TARGET, measures, role, selected.capacity) is None


def test_bad_native_time_median_does_not_produce_a_conditional_trip():
    role = context("bulk_cargo", 100, loaded=20, empty=40, reference=100)
    for seconds in (float("nan"), float("inf"), -1, True):
        measures = replace(MEASURES, jump_seconds=(seconds, 3))
        assert loops._role_problem(role, measures) == "travel_time_unknown"
        assert loops._declared_route(loops.Place(1, "Origin"), 100, TARGET, measures, role, 100) is None
