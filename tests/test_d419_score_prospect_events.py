# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Event counts do not prove the distinct-asteroid calibration sample."""

import json
from dataclasses import replace

import pytest

from emerit import prospect_aggregate, score, trials
from emerit.storage import repo
from tests.test_candidates import RULES
from tests.test_d418_derived_consistency import ADDRESS, STAMP, _event

RING = "Synthetic 2 A Ring"
RULES = replace(RULES, verification=replace(RULES.verification, prospect_min_asteroids=2))


def _material(value):
    return {"Name": "platinum", "Proportion": value}


def _session(conn, settings, observations, *, refined=False):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO journal_files (file_id,file_name,first_seen_at) VALUES (1,'synthetic',?)", (STAMP,))
    _event(conn, 1, "FSDJump", {"StarSystem": "Synthetic", "SystemAddress": ADDRESS})
    _event(conn, 2, "SupercruiseExit", {"BodyType": "PlanetaryRing", "Body": RING})
    for index, materials in enumerate(observations, 3):
        _event(conn, index, "ProspectedAsteroid", {"Materials": materials})
    if refined:
        _event(conn, len(observations) + 3, "MiningRefined", {"Type": "platinum"})
    repo.upsert_body_rings(
        conn,
        ADDRESS,
        "Synthetic",
        5,
        "Synthetic 2",
        None,
        [{"name": RING, "class": "eRingClass_Metalic"}],
        None,
        STAMP,
        "synthetic",
    )
    repo.upsert_ring_signals(conn, ADDRESS, "Synthetic", 6, RING, {"platinum": 1}, STAMP, "synthetic")
    conn.execute("COMMIT")
    assert trials.ensure_derived(conn, settings, RULES)


@pytest.mark.parametrize(
    "observations",
    [
        [[_material(25), _material(25)], [_material(0)]],
        [[_material(25)], [_material(25)]],
        [[_material(25)], []],
        [[_material(25)], [_material(10), _material(20)]],
        [[_material(25)], [_material(25), {}]],
        [[_material(0)], [_material(0)]],
    ],
)
def test_event_threshold_and_refinement_do_not_establish_a_learned_hotspot_gain(conn, settings, observations):
    _session(conn, settings, observations, refined=True)
    row = conn.execute("SELECT prospected, prospect_event_summary FROM mining_sessions").fetchone()
    assert row["prospected"] == RULES.verification.prospect_min_asteroids
    assert isinstance(json.loads(row["prospect_event_summary"]), dict)
    assert score._hotspot_gains(conn, RULES) == ({}, {})
    calibration = score.calibrate(conn, RULES)
    assert calibration.hotspot_gain == calibration.hotspot_samples == {}


def test_unavailable_calibration_performs_no_sql_or_json_read(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Unavailable calibration must not inspect event evidence")

    class UnreadableConnection:
        execute = forbidden

    monkeypatch.setattr(score.json, "loads", forbidden)
    monkeypatch.setattr(prospect_aggregate, "from_json", forbidden)
    assert score._hotspot_gains(UnreadableConnection(), object()) == ({}, {})


def test_independent_prior_and_sale_calculation_remain_available(conn, settings):
    _session(conn, settings, [[_material(25)], [_material(25)]])
    prior = RULES.frequency_of("platinum", "metallic")
    sale = score.merits_of_sale(RULES.score, RULES.score.merits_coefficient, 250_000)
    assert prior is not None and prior > 0 and sale > 0
    assert score._hotspot_gains(conn, RULES) == ({}, {})
    assert RULES.frequency_of("platinum", "metallic") == prior
    assert score.merits_of_sale(RULES.score, RULES.score.merits_coefficient, 250_000) == sale
