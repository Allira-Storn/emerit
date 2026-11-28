# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Use synthetic deliveries and market sales to test penalty normalization across activities."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from emerit import loops, score, trials
from emerit.app import present
from emerit.config import Settings
from emerit.rules import merits_before_advantage
from emerit.storage import repo
from tests.test_law_anchor import BASELINE, POWER, RULES, SQUADRON, _boosted, _paid, _place, _sale, _world

PENALIZED = 810_480
PENALTY_FACTOR = 5 / 8


def _delivery(
    conn: sqlite3.Connection, handin_id: int, address: int, name: str, units: int, merits: int, at: str
) -> None:
    conn.execute(
        "INSERT INTO handins (handin_id, event_id, visit_id, handed_at, system_address, star_system, controlling_power,"
        " powerplay_state, pp_activity, kind, detail, items, credits, merits) VALUES (?, ?, 900, ?, ?, ?, NULL,"
        " 'Exploited', 'undermining', 'power_delivery', 'Rapports stratégiques de Lavigny', ?, 0, ?)",
        (handin_id, 7000 + handin_id, at, address, name, units, merits),
    )


def _resale(
    conn: sqlite3.Connection,
    sale_id: int,
    address: int,
    name: str,
    power: str,
    tons: int,
    price: int,
    paid: int,
    merits: int,
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, station_type, commodity, tons, sell_price, total_sale,"
        " avg_price_paid, mined, merits, system_address, star_system, controlling_power, powerplay_state, pp_activity)"
        " VALUES (?, ?, 900, ?, 'Coriolis', 'biowaste', ?, ?, ?, ?, 0, ?, ?, ?, ?, 'Exploited', 'undermining')",
        (sale_id, 8000 + sale_id, at, tons, price, tons * price, paid, merits, address, name, power),
    )


def _mixed_loop(conn: sqlite3.Connection) -> None:
    """Seed baseline and penalized deliveries, mined sales and discounted resales."""
    _world(conn)
    _place(conn, PENALIZED, "Topaz Reach", "Denton Patreus", "Exploited", "Orchard Cooperative.")
    repo.set_squadron_state(conn, SQUADRON)
    repo.set_system_penalties(conn, BASELINE, "Baseline Reach", "standard", "standard", 2886, "2025-04-29T15:30:00Z")
    for sale_id, total in enumerate((7_420_000, 9_310_000, 12_450_000), start=1):
        _sale(
            conn, sale_id, BASELINE, "Li Yong-Rui", _boosted(_paid(total)), total=total, sold_at="2025-04-27T12:00:00Z"
        )
    iridium = 200 * 250_000
    paid = _boosted(_paid(iridium, PENALTY_FACTOR))
    assert paid == 26_754
    _sale(conn, 4, PENALIZED, "Denton Patreus", paid, total=iridium, sold_at="2025-05-06T14:30:00Z")
    _delivery(conn, 1, BASELINE, "Baseline Reach", 180, 1584, "2025-04-26T10:10:00Z")
    _delivery(conn, 2, BASELINE, "Baseline Reach", 260, 2288, "2025-04-27T11:20:00Z")
    _delivery(conn, 3, BASELINE, "Baseline Reach", 140, 1232, "2025-04-27T12:10:00Z")
    _delivery(conn, 4, PENALIZED, "Topaz Reach", 320, 1760, "2025-05-06T15:10:00Z")
    # The baseline power is vulnerable to market flooding. The second power is not.
    _resale(conn, 11, BASELINE, "Baseline Reach", "Li Yong-Rui", 300, 72, 95, 525, "2025-04-26T10:35:00Z")
    _resale(conn, 12, BASELINE, "Baseline Reach", "Li Yong-Rui", 420, 55, 75, 765, "2025-04-27T11:30:00Z")
    _resale(conn, 13, BASELINE, "Baseline Reach", "Li Yong-Rui", 280, 86, 110, 475, "2025-04-27T12:20:00Z")
    _resale(conn, 14, PENALIZED, "Topaz Reach", "Denton Patreus", 640, 42, 60, 500, "2025-05-06T15:20:00Z")


def _penalized_target(calibration: score.Calibration) -> loops.Target:
    """Use the same locally measured penalty for the target's delivery and resale estimates."""
    context = score.Context(
        activity="undermining",
        system_ratio=calibration.system_ratios.get(PENALIZED),
        system_samples=calibration.system_samples.get(PENALIZED, 0),
    )
    penalty = score.penalty_factor(context, calibration, RULES)
    return loops.Target(
        loops.Place(PENALIZED, "Topaz Reach", (12.0, 26.0, -7.0), "Exploited"),
        "undermining",
        "Denton Patreus",
        0.15,
        merit_bonus=0.10,
        penalty=penalty.value,
        penalty_known=score.penalty_known(penalty, context),
        penalty_detail=penalty.detail,
    )


def test_deliveries_and_resales_are_pooled_at_the_no_penalty_level(conn: sqlite3.Connection) -> None:
    """Normalize both delivery and resale observations before combining different systems."""
    _mixed_loop(conn)
    calibration = score.calibrate(conn, RULES, power=POWER)
    measures = calibration.loops
    assert calibration.system_ratios[PENALIZED] == pytest.approx(PENALTY_FACTOR, abs=0.001)
    baseline = sum(merits_before_advantage(m, 0.10) for m in (1584, 2288, 1232)) / (180 + 260 + 140)
    pooled = measures.delivery_by_effect["undermining"]
    assert pooled.per_unit == pytest.approx(baseline, abs=0.002) and pooled.units == 900 and pooled.deliveries == 4
    assert pooled.assumed == 0 and pooled.systems[0] == ("Baseline Reach", 1.0)
    assert pooled.systems[1][0] == "Topaz Reach" and pooled.systems[1][1] == pytest.approx(PENALTY_FACTOR, abs=0.001)
    # Each system retains the original observed award.
    assert measures.deliveries[(PENALIZED, "undermining")] == loops.DeliveryValue(5.5, 320, 1)
    plain = loops.delivery_values(conn, RULES)[1][
        "undermining"
    ]  # Pool once without normalizing penalties for comparison.
    assert plain.per_unit == pytest.approx((4640 + 1600) / 900, abs=0.001) and plain.systems[1] == ("Topaz Reach", 1.0)
    # The shared flooding law removes both the system penalty and the power's vulnerability.
    flood = measures.flood_by_effect["undermining"]
    assert flood.at_zero == pytest.approx(RULES.verification.flood_merits_at_zero / 1.5, abs=0.002)
    assert flood.sales == 4 and flood.tons == 300 + 420 + 280 + 640 and flood.assumed == 0
    assert dict(flood.systems)["Topaz Reach"] == pytest.approx(PENALTY_FACTOR, abs=0.001)


def test_a_measure_whose_penalties_nothing_says_is_left_aside(conn: sqlite3.Connection) -> None:
    """Prefer known source penalties and disclose how many observations were left aside."""
    _mixed_loop(conn)
    _place(conn, 4004, "Ailleurs", "Li Yong-Rui", "Exploited")
    _delivery(conn, 5, 4004, "Ailleurs", 120, 960, "2025-05-01T12:00:00Z")
    measures = score.calibrate(conn, RULES, power=POWER).loops
    pooled = measures.delivery_by_effect["undermining"]
    assert pooled.deliveries == 4 and pooled.left == 1 and pooled.assumed == 0
    assert [name for name, _factor in pooled.systems] == ["Baseline Reach", "Topaz Reach"]
    assert measures.deliveries[(4004, "undermining")].per_unit == 8.0
    calibration = score.Calibration(loops=measures)
    place = loops.Place(1, "Cible", (10.0, 0.0, 0.0), "Exploited")
    read = loops.Target(place, "undermining", "Li Yong-Rui", 0.15, penalty=1.0, penalty_detail="relevé Standard")
    text = loops._unit_value(read, RULES, calibration, POWER).text
    assert "1 livraison(s) aux pénalités non mesurées laissée(s) de côté" in text
    alone = loops.delivery_values(conn, RULES, lambda *_args: loops.SystemLevel(0.5, False, 0.10))[1]["undermining"]
    assert alone.deliveries == 5 and alone.assumed == 5 and alone.left == 0


def test_a_system_takes_its_own_penalties_back(conn: sqlite3.Connection) -> None:
    """Restore the destination's own penalty after normalizing the observed payouts."""
    _mixed_loop(conn)
    calibration = score.calibrate(conn, RULES, power=POWER)
    target = _penalized_target(calibration)
    assert target.penalty_known and "rendement mesuré dans ce système" in target.penalty_detail
    unit = loops._unit_value(target, RULES, calibration, POWER)
    assert unit.grade == "B" and unit.value == pytest.approx(1760 / 320, abs=0.01)
    assert unit.text.startswith("5,50 mérites l'unité : 8,00 mesurés sur tes 4 livraison(s) en déstabilisation")
    assert "au niveau sans pénalité (Topaz Reach ramenée de ×0,62)" in unit.text
    assert "; × 0,62 ici (rendement mesuré dans ce système : 1 vente(s) appariée(s) ici)" in unit.text
    assert unit.text.endswith(", puis ton avantage d'escadron +10%")
    per_ton = loops._per_ton(target, 42, RULES, calibration, POWER)
    assert per_ton.grade == "B" and per_ton.value * 640 == pytest.approx(500, abs=2)
    assert "au niveau sans pénalité (Topaz Reach ramenée de ×0,62), hors vulnérabilité ; × 0,62 ici" in per_ton.text
    # At the reference level, restore the common per-unit payout.
    bare = replace(target, penalty=1.0, penalty_detail="")
    assert loops._unit_value(bare, RULES, calibration, POWER).value == pytest.approx(
        1760 / 320 / PENALTY_FACTOR, abs=0.01
    )


def test_unmeasured_penalties_lower_the_confidence_and_say_so() -> None:
    """Unknown source or target penalties lower confidence for applicable activities."""
    pooled = loops.DeliveryValue(8.0, 900, 4, 0, (("Baseline Reach", 1.0), ("Ailleurs", 0.5)), 1)
    measures = loops.LoopMeasures(delivery_by_effect={"undermining": pooled})
    calibration = score.Calibration(loops=measures)
    place = loops.Place(1, "Cible", (10.0, 0.0, 0.0), "Exploited")
    known = loops.Target(place, "undermining", "Li Yong-Rui", 0.15, penalty=1.0, penalty_detail="relevé Standard")
    value = loops._unit_value(known, RULES, calibration, POWER)
    assert (
        value.grade == "C" and "dont 1 livraison(s) aux pénalités non mesurées, indicatives ou supposées" in value.text
    )
    assert "(Ailleurs ramenée de ×0,50 ; dont 1 livraison(s)" in value.text
    measured = replace(pooled, systems=(("Baseline Reach", 1.0),), assumed=0)
    calibration = score.Calibration(loops=loops.LoopMeasures(delivery_by_effect={"undermining": measured}))
    assert loops._unit_value(known, RULES, calibration, POWER).grade == "B"
    assumed = replace(known, penalty=0.5, penalty_known=False, penalty_detail="niveau supposé")
    value = loops._unit_value(assumed, RULES, calibration, POWER)
    assert (
        value.grade == "C" and value.value == pytest.approx(8.0 * 0.5) and "; × 0,50 ici (niveau supposé)" in value.text
    )
    unknown = replace(known, penalty=None, penalty_known=False, penalty_detail="SSP non relevée")
    value = loops._unit_value(unknown, RULES, calibration, POWER)
    assert value.grade == "C" and value.value == pytest.approx(8.0)
    assert "; pénalités de ce système non comptées (SSP non relevée)" in value.text
    ours = loops.Target(place, "reinforcement", POWER, -0.35)
    assert ours.penalty_text() == (1.0, "", True)


def test_a_resale_expects_what_its_system_pays(conn: sqlite3.Connection, settings: Settings) -> None:
    """The calibrated resale expectation includes the target's penalty and the squadron advantage."""
    _mixed_loop(conn)
    deriver = trials.Deriver(settings, RULES, squadron=repo.squadron_state(conn))
    deriver.set_law(score.sale_law(conn, RULES, power=POWER))

    def resale(**fields: object) -> trials.Sale:
        sale = trials.Sale(
            sale_id=1, event_id=1, visit_id=1, sold_at="2025-05-06T15:20:00Z", market_id=85_102,
            station_name="Topaz Port", station_type="Coriolis", system_address=PENALIZED, star_system="Topaz Reach",
            controlling_power="Denton Patreus", powerplay_state="Exploited", pp_activity="undermining",
            commodity="biowaste", tons=640, sell_price=42, total_sale=26_880, avg_price_paid=60, mined=False,
        )  # fmt: skip
        for key, value in fields.items():
            setattr(sale, key, value)
        return sale

    biowaste = resale()
    assert deriver.resold_cheap(biowaste)
    expected, focused = deriver.expectation(biowaste)
    assert expected == 500 and focused is not None and focused > expected
    unpenalized = trials.Deriver(settings, RULES, squadron=repo.squadron_state(conn))
    assert unpenalized.expectation(biowaste)[0] == 728  # Without calibration, only the rule's base payout applies.
    baseline = resale(system_address=BASELINE, star_system="Baseline Reach", controlling_power="Li Yong-Rui", tons=420, sell_price=55,
                 total_sale=420 * 55, avg_price_paid=75, sold_at="2025-04-27T11:30:00Z")  # fmt: skip
    assert deriver.expectation(baseline)[0] == 765
    for other in (
        resale(mined=True),
        resale(from_carrier=True),
        resale(sell_price=520, total_sale=640 * 520),
        resale(station_type="FleetCarrier"),
        resale(pp_activity="acquisition"),  # The sale provides no evidence of an acquisition conflict.
        resale(avg_price_paid=0),
    ):
        assert not deriver.resold_cheap(other)
    assert deriver.expectation(resale(pp_activity="reinforcement")) == (None, None)


def test_the_last_sale_line_waits_for_a_resale() -> None:
    """A pending resale discloses its expected merits until the matching event arrives."""
    sale = {
        "sold_at": "2025-05-06T15:20:00Z",
        "station_name": "Topaz Port",
        "commodity": "biowaste",
        "tons": 640,
        "total_sale": 26_880,
        "sell_price": 42,
        "mined": 0,
        "merits": None,
        "expected_merits": 500.0,
    }
    docking = {"system_address": PENALIZED, "sold_at": sale["sold_at"], "station_name": "Topaz Port", "sales": [sale]}
    state, text = present.docking_sale(docking, PENALIZED)
    assert state == present.WAIT and text.endswith("Topaz Port : environ 500 mérites attendus, pas encore reçus")
    state, text = present.docking_sale({**docking, "sales": [{**sale, "merits": 500}]}, PENALIZED)
    assert state == present.DONE and text.endswith("Topaz Port, 500 mérites")
